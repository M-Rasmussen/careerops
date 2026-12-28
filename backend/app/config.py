"""Application settings read from environment variables."""

import os
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from sqlalchemy import URL


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value


@dataclass(frozen=True)
class Settings:
    db_user: str
    db_password: str
    db_host: str
    db_port: int
    db_name: str

    def database_url(self, database: str | None = None) -> URL:
        # URL.create escapes special characters in credentials safely.
        return URL.create(
            "postgresql+psycopg",
            username=self.db_user,
            password=self.db_password,
            host=self.db_host,
            port=self.db_port,
            database=database or self.db_name,
        )


def get_settings() -> Settings:
    return Settings(
        db_user=_require("POSTGRES_USER"),
        db_password=_require("POSTGRES_PASSWORD"),
        db_host=os.environ.get("POSTGRES_HOST", "db"),
        db_port=int(os.environ.get("POSTGRES_PORT", "5432")),
        db_name=_require("POSTGRES_DB"),
    )


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    value = int(os.environ.get(name) or default)
    if value < minimum:
        raise RuntimeError(f"{name} must be >= {minimum}")
    return value


@dataclass(frozen=True)
class AISettings:
    """Optional AI provider settings. Missing values leave AI disabled; the tracker works without them."""

    provider: str  # "" (disabled) or "openai" (any OpenAI-compatible /chat/completions API)
    model: str
    base_url: str
    api_key: str = field(repr=False)  # never logged, returned by the API, or sent to the frontend
    max_output_tokens: int = 2000
    # Newer OpenAI models reject max_tokens and require max_completion_tokens; most other servers want max_tokens.
    token_param: str = "max_tokens"
    max_steps: int = 6
    timeout_seconds: int = 60
    max_runs_per_day: int = 20

    @property
    def configured(self) -> bool:
        return self.provider == "openai" and bool(self.model and self.base_url)


TOKEN_PARAMS = ("max_tokens", "max_completion_tokens")


def get_ai_settings() -> AISettings:
    token_param = os.environ.get("AI_TOKEN_PARAM", "").strip() or "max_tokens"
    if token_param not in TOKEN_PARAMS:
        raise RuntimeError(f"AI_TOKEN_PARAM must be one of {', '.join(TOKEN_PARAMS)}")
    return AISettings(
        provider=os.environ.get("AI_PROVIDER", "").strip().lower(),
        model=os.environ.get("AI_MODEL", "").strip(),
        base_url=os.environ.get("AI_BASE_URL", "").strip().rstrip("/"),
        api_key=os.environ.get("AI_API_KEY", "").strip(),
        max_output_tokens=_int_env("AI_MAX_OUTPUT_TOKENS", 2000),
        token_param=token_param,
        max_steps=_int_env("AI_MAX_STEPS", 6),
        timeout_seconds=_int_env("AI_TIMEOUT_SECONDS", 60),
        max_runs_per_day=_int_env("AI_MAX_RUNS_PER_DAY", 20, minimum=0),
    )


def _bool_env(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    return default if not value else value in ("1", "true", "yes", "on")


# --- AI document generation (Stage 2D): local Ollama and cloud OpenRouter models, server-side configuration only ---
# Clients choose a model only by its id from GENERATION_MODELS; base URLs are never taken from a request. Independent
# of the AI_* job-matching settings above.

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
GENERATION_PROVIDERS = ("ollama", "openrouter", "chatgpt")  # chatgpt: the user's ChatGPT plan (Sign in with ChatGPT)
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")


@dataclass(frozen=True)
class GenerationModel:
    provider: str  # "ollama" (local, no cost), "openrouter" (cloud, metered) or "chatgpt" (cloud, the ChatGPT plan)
    model: str  # the provider's model id, e.g. "qwen3:8b-q4_K_M", "vendor/model-name" or a ChatGPT model slug

    @property
    def id(self) -> str:
        return f"{self.provider}:{self.model}"

    @property
    def local(self) -> bool:
        return self.provider == "ollama"

    @property
    def subscription(self) -> bool:
        """Uses the connected ChatGPT plan: no USD cost, but a limited allowance (never treated as unlimited)."""
        return self.provider == "chatgpt"


@dataclass(frozen=True)
class ChatGPTSettings:
    """Sign in with ChatGPT (plan usage). Credentials live in `state_dir` (a dedicated Docker volume: never the
    database, its backups, logs or the frontend). Inference with applicant data stays off until explicitly enabled
    (CHATGPT_APPLICANT_DATA_ENABLED) after reviewing the privacy implications: OpenAI doesn't document retention or
    training for plan usage, and store=false is not zero retention."""

    state_dir: str = "/var/lib/careerops/chatgpt"
    callback_port: int = 8000  # the API's published host port: redirect http://127.0.0.1:<port>/auth/callback
    applicant_data_enabled: bool = False
    deadline_seconds: int = 240  # total wall-clock time of one request, stream included
    max_output_chars: int = 60_000  # streamed answer cap (the route accepts no max_output_tokens)
    max_requests_per_day: int = 40  # CareerOps' own ceiling per UTC day (the plan's allowance is shared and unreported)
    # Reasoning effort per task for ChatGPT models ("" = GENERATION_REASONING_EFFORT); sent only when the model
    # advertises that level, else the model's default is used.
    writer_reasoning_effort: str = ""  # résumé generation, revision and correction
    assistant_reasoning_effort: str = ""  # the Career assistant

    def effort_for(self, kind: str, fallback: str) -> str:
        """The reasoning effort for a metered call of `kind` (assistant_chat = the assistant; anything else is résumé
        writing)."""
        return (self.assistant_reasoning_effort if kind == "assistant_chat" else self.writer_reasoning_effort) or fallback


@dataclass(frozen=True)
class GenerationSettings:
    models: tuple[GenerationModel, ...] = ()
    default_model: str | None = None  # never a paid model unless explicitly configured
    openrouter_api_key: str = field(default="", repr=False)  # never logged, returned by the API, or sent to the frontend
    ollama_base_url: str = "http://ollama:11434/v1"
    monthly_budget_usd: Decimal = Decimal("5.00")  # cloud spending per UTC calendar month (CareerOps' own guard)
    max_cost_per_generation_usd: Decimal = Decimal("0.25")  # worst-case estimate for one whole generation
    max_output_tokens: int = 4000  # includes reasoning tokens on OpenRouter
    timeout_seconds: int = 300  # per connect / socket read
    require_zdr: bool = False  # OpenRouter: route only to zero-data-retention endpoints
    reasoning_effort: str = ""  # "" = cap reasoning at half the output limit; else OpenRouter reasoning.effort
    writer_model: str | None = None  # résumé generation, revision and page fitting (GENERATION_WRITER_MODEL)
    assistant_model: str | None = None  # consultation questions and the conversation (GENERATION_ASSISTANT_MODEL)
    chatgpt: ChatGPTSettings = field(default_factory=ChatGPTSettings)

    @property
    def cloud_configured(self) -> bool:
        return bool(self.openrouter_api_key)

    def find(self, model_id: str) -> GenerationModel | None:
        """Only allowlisted models; anything else (including arbitrary ids from a client) is None."""
        return next((m for m in self.models if m.id == model_id), None)

    def model_for(self, task: str, requested: str | None = None) -> str | None:
        """The model a task uses: the configured writer/assistant model when set, else the requested one, else the
        default. Configured task models take precedence over a client's choice."""
        configured = self.writer_model if task == "writer" else self.assistant_model if task == "assistant" else None
        return configured or requested or self.default_model or (self.models[0].id if self.models else None)


def _effort(raw: str) -> str:
    value = raw.strip().lower()
    if value not in ("", "none", "minimal", "low", "medium", "high"):
        raise RuntimeError("GENERATION_REASONING_EFFORT must be one of none, minimal, low, medium, high (or empty)")
    return value


def _decimal_env(name: str, default: str) -> Decimal:
    raw = os.environ.get(name, "").strip() or default
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise RuntimeError(f"{name} must be a decimal amount in USD") from None
    if not value.is_finite() or value < 0:
        raise RuntimeError(f"{name} must be a non-negative amount in USD")
    return value


def _http_url(name: str, default: str) -> str:
    value = (os.environ.get(name, "").strip() or default).rstrip("/")
    if not re.match(r"^https?://[^\s/]+", value):
        raise RuntimeError(f"{name} must be an http(s) URL")
    return value


def parse_generation_models(raw: str) -> tuple[GenerationModel, ...]:
    """"ollama:qwen3:8b-q4_K_M, openrouter:vendor/model" -> allowlist. Invalid entries stop startup (no guessing)."""
    models: list[GenerationModel] = []
    for entry in (e.strip() for e in raw.split(",")):
        if not entry:
            continue
        provider, _, model = entry.partition(":")
        if provider not in GENERATION_PROVIDERS or not _MODEL_ID.match(model) or "//" in model:  # an id, never a URL
            raise RuntimeError("GENERATION_MODELS entries must look like ollama:<model>, openrouter:<vendor/model> or "
                               "chatgpt:<model>")
        if all(m.id != entry for m in models):
            models.append(GenerationModel(provider, model))
    return tuple(models)


def get_generation_settings() -> GenerationSettings:
    models = parse_generation_models(os.environ.get("GENERATION_MODELS", ""))
    default = os.environ.get("GENERATION_DEFAULT_MODEL", "").strip() or None
    if default and all(m.id != default for m in models):
        raise RuntimeError("GENERATION_DEFAULT_MODEL must be one of GENERATION_MODELS")
    if default is None:  # a local model may be the implicit default; a paid one never is
        default = next((m.id for m in models if m.local), None)
    tasks = {}
    for name in ("GENERATION_WRITER_MODEL", "GENERATION_ASSISTANT_MODEL"):
        tasks[name] = os.environ.get(name, "").strip() or None
        if tasks[name] and all(m.id != tasks[name] for m in models):
            raise RuntimeError(f"{name} must be one of GENERATION_MODELS")
    return GenerationSettings(
        models=models,
        default_model=default,
        openrouter_api_key=os.environ.get("OPENROUTER_API_KEY", "").strip(),
        ollama_base_url=_http_url("GENERATION_OLLAMA_BASE_URL", "http://ollama:11434/v1"),
        monthly_budget_usd=_decimal_env("GENERATION_MONTHLY_BUDGET_USD", "5.00"),
        max_cost_per_generation_usd=_decimal_env("GENERATION_MAX_COST_USD", "0.25"),
        max_output_tokens=_int_env("GENERATION_MAX_OUTPUT_TOKENS", 4000),
        timeout_seconds=_int_env("GENERATION_TIMEOUT_SECONDS", 300),
        require_zdr=_bool_env("OPENROUTER_REQUIRE_ZDR", False),
        reasoning_effort=_effort(os.environ.get("GENERATION_REASONING_EFFORT", "")),
        writer_model=tasks["GENERATION_WRITER_MODEL"],
        assistant_model=tasks["GENERATION_ASSISTANT_MODEL"],
        chatgpt=get_chatgpt_settings(),
    )


def get_chatgpt_settings() -> ChatGPTSettings:
    return ChatGPTSettings(
        state_dir=os.environ.get("CHATGPT_STATE_DIR", "").strip() or "/var/lib/careerops/chatgpt",
        callback_port=_int_env("CHATGPT_CALLBACK_PORT", 8000),
        applicant_data_enabled=_bool_env("CHATGPT_APPLICANT_DATA_ENABLED", False),
        deadline_seconds=_int_env("CHATGPT_DEADLINE_SECONDS", 240),
        max_output_chars=_int_env("CHATGPT_MAX_OUTPUT_CHARS", 60_000, minimum=1_000),
        max_requests_per_day=_int_env("CHATGPT_MAX_REQUESTS_PER_DAY", 40, minimum=0),
        writer_reasoning_effort=_chatgpt_effort("CHATGPT_WRITER_REASONING_EFFORT"),
        assistant_reasoning_effort=_chatgpt_effort("CHATGPT_ASSISTANT_REASONING_EFFORT"),
    )


def _chatgpt_effort(name: str) -> str:
    value = os.environ.get(name, "").strip().lower()
    if value and not re.fullmatch(r"[a-z]{1,20}", value):
        raise RuntimeError(f"{name} must be a reasoning level such as low, medium or high (or empty)")
    return value


@dataclass(frozen=True)
class GmailSettings:
    """The Gmail connection (read-only, Google's OAuth for a Personal mode project). The client secret and the
    encryption key never leave the server; tokens are stored encrypted in `state_dir` (a dedicated Docker volume:
    never the database, its backups, logs or the browser)."""

    client_id: str = ""
    client_secret: str = field(default="", repr=False)
    encryption_key: str = field(default="", repr=False)  # 32 random bytes, base64 (GMAIL_ENCRYPTION_KEY)
    state_dir: str = "/var/lib/careerops/gmail"
    callback_port: int = 8000  # the API's published host port: redirect http://localhost:<port>/auth/google/callback
    retention_days: int = 90  # unlinked informational / dismissed conversations (GMAIL_RETENTION_DAYS, at least 31)


def get_gmail_settings() -> GmailSettings:
    return GmailSettings(
        client_id=os.environ.get("GMAIL_CLIENT_ID", "").strip(),
        client_secret=os.environ.get("GMAIL_CLIENT_SECRET", "").strip(),
        encryption_key=os.environ.get("GMAIL_ENCRYPTION_KEY", "").strip(),
        state_dir=os.environ.get("GMAIL_STATE_DIR", "").strip() or "/var/lib/careerops/gmail",
        callback_port=_int_env("GMAIL_CALLBACK_PORT", 8000),
        retention_days=max(31, _int_env("GMAIL_RETENTION_DAYS", 90)),
    )


@dataclass(frozen=True)
class DiscoverySettingsEnv:
    """Discovery provider switches and request budgets. JSearch is off unless explicitly enabled with a key."""

    himalayas_enabled: bool = False  # employer ATS boards are the primary source
    himalayas_max_pages: int = 1  # pages per role-family query
    jsearch_enabled: bool = False
    jsearch_api_key: str = field(default="", repr=False)  # server-side only; never returned by the API
    jsearch_monthly_limit: int = 100  # every attempt, including retries, counts
    jsearch_max_requests_per_run: int = 5
    jsearch_cache_hours: int = 24  # a query fetched more recently than this is not re-requested
    # Board synchronization (background worker in the API process; PostgreSQL task queue).
    worker_enabled: bool = True  # processes queued runs; off = runs stay queued
    auto_sync_enabled: bool = True  # scheduler: queue boards whose next sync is due
    sync_interval_hours: int = 24
    sync_concurrency: int = 2  # boards fetched at the same time (each provider host still rate-limited)
    min_resync_minutes: int = 60  # Run discovery skips boards synced more recently (reported as deferred)
    max_verifications_per_run: int = 5

    @property
    def jsearch_configured(self) -> bool:
        return self.jsearch_enabled and bool(self.jsearch_api_key)


def get_discovery_env() -> DiscoverySettingsEnv:
    return DiscoverySettingsEnv(
        himalayas_enabled=_bool_env("DISCOVERY_HIMALAYAS_ENABLED", False),
        himalayas_max_pages=_int_env("DISCOVERY_HIMALAYAS_MAX_PAGES", 1),
        jsearch_enabled=_bool_env("JSEARCH_ENABLED", False),
        jsearch_api_key=os.environ.get("JSEARCH_API_KEY", "").strip(),
        jsearch_monthly_limit=_int_env("JSEARCH_MONTHLY_REQUEST_LIMIT", 100, minimum=0),
        jsearch_max_requests_per_run=_int_env("JSEARCH_MAX_REQUESTS_PER_RUN", 5, minimum=0),
        jsearch_cache_hours=_int_env("JSEARCH_CACHE_HOURS", 24, minimum=0),
        worker_enabled=_bool_env("DISCOVERY_WORKER_ENABLED", True),
        auto_sync_enabled=_bool_env("DISCOVERY_AUTO_SYNC_ENABLED", True),
        sync_interval_hours=_int_env("DISCOVERY_SYNC_INTERVAL_HOURS", 24),
        sync_concurrency=_int_env("DISCOVERY_SYNC_CONCURRENCY", 2),
        min_resync_minutes=_int_env("DISCOVERY_MIN_RESYNC_MINUTES", 60, minimum=0),
        max_verifications_per_run=_int_env("DISCOVERY_MAX_VERIFICATIONS_PER_RUN", 5, minimum=0),
    )


@dataclass(frozen=True)
class MatchingQueueEnv:
    """Automatic AI matching queue (Stage 2D.9B). The model, its timeout and the daily limit are the AI_* settings."""

    worker_enabled: bool = False  # legacy AI matching: off unless MATCHING_WORKER_ENABLED=true (queued assessments wait)
    concurrency: int = 1  # model calls at the same time, across every API process (enforced at claim)
    max_attempts: int = 3  # per task; provider outages don't count (they pause the whole queue instead)
    max_enqueue: int = 5000  # jobs queued by one action; the rest are queued by the next one
    retry_base_seconds: int = 60  # backoff after a failed attempt: base, 2x base, ...
    outage_backoff_seconds: int = 300  # first pause after the local model is unreachable (doubles, at most 1 h)
    poll_seconds: float = 5.0


def get_matching_queue_env() -> MatchingQueueEnv:
    return MatchingQueueEnv(
        worker_enabled=_bool_env("MATCHING_WORKER_ENABLED", False),
        concurrency=min(_int_env("MATCHING_CONCURRENCY", 1), 4),
        max_attempts=_int_env("MATCHING_MAX_ATTEMPTS", 3),
        max_enqueue=_int_env("MATCHING_MAX_ENQUEUE", 5000),
        retry_base_seconds=_int_env("MATCHING_RETRY_BASE_SECONDS", 60),
        outage_backoff_seconds=_int_env("MATCHING_OUTAGE_BACKOFF_SECONDS", 300),
    )


def get_resume_max_bytes() -> int:
    """Largest resume upload accepted for import (RESUME_MAX_BYTES, default 5 MiB)."""
    return _int_env("RESUME_MAX_BYTES", 5 * 1024 * 1024)


@dataclass(frozen=True)
class DocumentSettings:
    max_bytes: int  # largest accepted document file
    library_max_bytes: int  # total size of unique stored files (identical files count once)


def get_document_settings() -> DocumentSettings:
    return DocumentSettings(
        max_bytes=_int_env("DOCUMENT_MAX_BYTES", 5 * 1024 * 1024),
        library_max_bytes=_int_env("DOCUMENT_LIBRARY_MAX_BYTES", 250 * 1024 * 1024),
    )
