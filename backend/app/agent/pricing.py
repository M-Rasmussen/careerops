"""OpenRouter model prices and conservative cost estimates. Prices change: they are read from OpenRouter's public
model list (no API key, nothing about the user is sent) and cached briefly; a model without a valid price is refused,
never guessed. All money is Decimal USD."""

import http.client
import json
import math
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from app.config import OPENROUTER_BASE_URL

Opener = Callable[..., Any]
MAX_CATALOG_BYTES = 32_000_000
CACHE_SECONDS = 3600
MILLION = Decimal(1_000_000)


class PricingUnavailableError(Exception):
    """No valid current price for this model (catalog unreachable, model unknown, or a missing/invalid price)."""


@dataclass(frozen=True)
class ModelPrice:
    prompt: Decimal  # USD per input token
    completion: Decimal  # USD per output token (the higher of completion and internal_reasoning)
    request: Decimal  # USD per request
    structured_outputs: bool  # the model lists structured_outputs / response_format support
    reasoning: bool = False  # the model accepts OpenRouter's `reasoning` parameter (a thinking-token budget)


def _usd(value: object) -> Decimal:
    if not isinstance(value, str):
        raise ValueError("price must be a string")
    price = Decimal(value)
    if not price.is_finite() or price < 0:  # "-1" marks a router or variable price
        raise ValueError("price must be a known, non-negative amount")
    return price


def parse_models(raw: bytes) -> dict[str, ModelPrice]:
    """GET /api/v1/models -> {model id: price}. Models whose prices are missing or invalid are left out."""
    try:
        items = json.loads(raw)["data"]
    except (ValueError, KeyError, TypeError):
        raise PricingUnavailableError("The model price list could not be read.") from None
    prices: dict[str, ModelPrice] = {}
    for item in items if isinstance(items, list) else []:
        try:
            p = item["pricing"]
            params = item.get("supported_parameters") or []
            prices[str(item["id"])] = ModelPrice(
                prompt=_usd(p["prompt"]),
                completion=max(_usd(p["completion"]), _usd(p.get("internal_reasoning", "0"))),
                request=_usd(p.get("request", "0")),
                structured_outputs=isinstance(params, list) and bool({"structured_outputs", "response_format"} & set(params)),
                reasoning=isinstance(params, list) and "reasoning" in params,
            )
        except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError):
            continue
    return prices


class PriceCatalog:
    """In-process cache of OpenRouter prices. shortcut: per API process, refetched hourly; fine for one local user."""

    def __init__(self, opener: Opener = urllib.request.urlopen, ttl_seconds: int = CACHE_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._open, self._ttl, self._clock = opener, ttl_seconds, clock
        self._prices: dict[str, ModelPrice] | None = None
        self._fetched = 0.0
        self._lock = threading.Lock()

    def price(self, model: str) -> ModelPrice:
        with self._lock:
            if self._prices is None or self._clock() - self._fetched > self._ttl:
                self._prices = self._fetch()
                self._fetched = self._clock()
            found = self._prices.get(model)
        if found is None:
            raise PricingUnavailableError("No current price is available for this model, so it can't be used.")
        return found

    def _fetch(self) -> dict[str, ModelPrice]:
        req = urllib.request.Request(f"{OPENROUTER_BASE_URL}/models", headers={"Accept": "application/json"})
        try:
            with self._open(req, timeout=30) as res:
                raw = res.read(MAX_CATALOG_BYTES + 1)
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):  # incl. a truncated body
            raise PricingUnavailableError("OpenRouter's model prices could not be fetched.") from None
        if len(raw) > MAX_CATALOG_BYTES:
            raise PricingUnavailableError("The model price list is too large.")
        return parse_models(raw)


def estimate_prompt_tokens(payload: object) -> int:
    """Deliberately high: 1 token per 2 UTF-8 bytes of the serialized request (English is ~4 bytes per token; CJK text
    ~1.5 tokens per 3-byte character). An estimate, not a guarantee."""
    return math.ceil(len(json.dumps(payload, ensure_ascii=False).encode()) / 2) + 16


def worst_case_cost(price: ModelPrice, prompt_tokens: int, max_output_tokens: int) -> Decimal:
    """Every allowed output token (reasoning included) at the completion price, plus the prompt and request price."""
    return price.prompt * prompt_tokens + price.completion * max_output_tokens + price.request


def max_price(price: ModelPrice) -> dict[str, str]:
    """OpenRouter `provider.max_price` (USD per million tokens): no endpoint dearer than the price we estimated with."""
    return {k: format((v * MILLION).normalize(), "f") for k, v in (("prompt", price.prompt), ("completion", price.completion))}
