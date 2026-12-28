"""AI usage ledger (agent_runs) and the cloud spending guard for document generation. Policy is deterministic code;
the model never sees or influences it.

A metered model call runs in three phases, so no database connection is held while the model works:
1. reserve  - one short transaction under an advisory lock: check the per-generation cap and the monthly budget
              against the worst-case estimate, and record the reservation;
2. call     - the provider request (no DB access);
3. settle   - one short transaction: the provider-reported cost replaces the reservation; when the outcome or the
              cost is uncertain, the estimate stays charged ("assumed"). Nothing that may have been billed is released.

Money is Decimal USD. Months are UTC calendar months by the run's start time. These are CareerOps' own conservative
estimates: the only hard cap is the spending limit set on the OpenRouter API key itself.

ChatGPT plan models (`chatgpt:<model>`, Sign in with ChatGPT) have no USD cost but a limited, shared allowance, so they
are never treated as unlimited: each request is counted against CareerOps' own daily ceiling
(CHATGPT_MAX_REQUESTS_PER_DAY) under SUBSCRIPTION_LOCK in the reservation transaction, a usage-limit error pauses plan
usage until the applicant resumes it, and nothing ever falls back to OpenRouter or a paid API. Applicant data is never
sent with plan usage unless CHATGPT_APPLICANT_DATA_ENABLED is set (retention and training for plan usage are
undocumented)."""

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, Decimal
from typing import Any

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session

from app.agent import pricing
from app.agent.provider import ModelProvider, ModelReply, ProviderError, build_generation_provider
from app.agent.chatgpt_provider import ChatGPTSubscriptionProvider
from app.config import GenerationModel, GenerationSettings
from app.models import AgentRun
from app.services import chatgpt_account

log = logging.getLogger(__name__)

BUDGET_LOCK = 4_041_002  # serializes reservations (transaction-scoped advisory lock)
SUBSCRIPTION_LOCK = 4_041_005  # serializes ChatGPT plan requests against the daily ceiling
STALE_AFTER = timedelta(hours=1)  # a reservation still open this long is treated as billed ("assumed")
# Refused by OpenRouter before any model work (bad request, credentials, credits / spending limit, moderation,
# rate limit, no eligible provider): nothing was billed, so the reservation is released.
NOT_BILLED = frozenset({400, 401, 402, 403, 404, 413, 422, 429, 503})
ZERO = Decimal(0)
MICRO_USD = Decimal("0.000001")  # the ledger's precision (NUMERIC(12, 6))


def ceil_usd(amount: Decimal) -> Decimal:
    """Rounds up to the ledger's precision, so storing never under-counts (PostgreSQL would round to nearest)."""
    return amount.quantize(MICRO_USD, rounding=ROUND_CEILING)

PRIVACY_DISCLOSURE = (
    "Local models (Ollama) run on this computer: nothing leaves it. Cloud models are reached through OpenRouter and "
    "the selected model's provider, outside this computer. Only the information a generation needs is sent (for a "
    "resume: your experience, projects, education and skills and the job description; never your contact details, "
    "work authorization, compensation or other answers). Every cloud request asks OpenRouter to use only providers "
    "that don't collect or train on your data (data_collection: deny); zero-data-retention routing is used when "
    "enabled. Keep OpenRouter's own prompt logging turned off in your OpenRouter account. CareerOps never logs "
    "prompts, generated text, provider error bodies or your API key."
)

PROVIDER_MESSAGES = {
    "auth": "OpenRouter rejected the API key. Check OPENROUTER_API_KEY.",
    "credits": "The OpenRouter account has no credits left.",
    "spending_limit": "The OpenRouter API key's spending limit has been reached.",
    "rate_limited": "OpenRouter is rate limiting requests. Try again later.",
    "no_provider": "No provider for this model meets the privacy, structured-output and price requirements.",
    "forbidden": "OpenRouter refused the request.",
    "timeout": "The model didn't answer in time.",
    "truncated": "The model's answer was cut off (output limit reached).",
    "invalid_response": "The model returned an answer that couldn't be read.",
    "provider_error": "The model provider reported an error during generation.",
    # ChatGPT plan (Sign in with ChatGPT)
    "usage_limit": "Your ChatGPT plan's usage limit was reached, so ChatGPT plan usage is paused in CareerOps. Check "
                   "Manage usage (chatgpt.com/settings/usage), then resume it in AI settings.",
    "chatgpt_auth": "ChatGPT rejected the session. Sign in again with Continue with ChatGPT in AI settings.",
    "not_eligible": "This ChatGPT account can't use its plan in CareerOps.",
    "unsupported_capability": "The request used something ChatGPT plan usage doesn't support.",
    "usage_unavailable": "ChatGPT plan usage is temporarily unavailable. Try again later.",
    "chatgpt_rate_limited": "ChatGPT is limiting requests. Try again later.",
    "chatgpt_error": "ChatGPT reported an error.",
    "refused": "The model declined to answer.",
    "incomplete": "The model's response was incomplete.",
    "interrupted": "The connection to ChatGPT was interrupted before the response completed.",
    "chatgpt_session": "The ChatGPT session couldn't be renewed. Try again later; if it keeps failing, check the "
                       "connection in AI settings.",
    # Local cancellations: CareerOps closed the connection; that doesn't confirm ChatGPT stopped working on it.
    "deadline": "ChatGPT didn't finish in time, so CareerOps stopped waiting and closed the connection. ChatGPT may "
                "still have finished the response on its side, and it may count toward your plan's usage.",
    "stalled": "ChatGPT stopped sending data, so CareerOps closed the connection. ChatGPT may still have finished the "
               "response on its side.",
    "output_limit": "The model's answer was longer than CareerOps allows.",
}


class UsageError(Exception):
    """A request refused by CareerOps before any provider call (user-facing message, no private data)."""


class ModelNotAllowedError(UsageError):
    pass


class CloudNotConfiguredError(UsageError):
    pass


class StructuredOutputUnsupportedError(UsageError):
    pass


class CostCapExceededError(UsageError):
    pass


class MonthlyBudgetExceededError(UsageError):
    pass


class SubscriptionDisabledError(UsageError):
    pass


class SubscriptionUnavailableError(UsageError):
    pass


class SubscriptionLimitError(UsageError):
    pass


def day_window(now: datetime) -> tuple[datetime, datetime]:
    start = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def subscription_requests(session: Session, now: datetime | None = None) -> int:
    """ChatGPT plan requests started this UTC day (every attempt counts, whatever its outcome)."""
    start, end = day_window(now or datetime.now(timezone.utc))
    return session.scalar(select(func.count()).select_from(AgentRun).where(
        AgentRun.provider == "chatgpt", AgentRun.started_at >= start, AgentRun.started_at < end)) or 0


def describe(error: ProviderError) -> str:
    return PROVIDER_MESSAGES.get(error.reason) or PROVIDER_MESSAGES.get(error.kind) or "The AI provider request failed."


def month_window(now: datetime) -> tuple[datetime, datetime]:
    start = now.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end


@dataclass(frozen=True)
class UsageTotals:
    reported: Decimal  # actual costs reported by the provider
    estimated: Decimal  # charged at the estimate because the actual cost is unknown
    reserved: Decimal  # in-flight reservations (worst case)

    @property
    def committed(self) -> Decimal:
        return self.reported + self.estimated + self.reserved


def totals(session: Session, *, since: datetime | None = None, until: datetime | None = None,
           operation_id: uuid.UUID | None = None) -> UsageTotals:
    R = AgentRun
    stmt = select(
        func.coalesce(func.sum(case((R.cost_status == "reported", R.reported_cost_usd), else_=ZERO)), ZERO),
        func.coalesce(func.sum(case((R.cost_status == "assumed", R.estimated_cost_usd), else_=ZERO)), ZERO),
        func.coalesce(func.sum(case((R.cost_status == "reserved", R.estimated_cost_usd), else_=ZERO)), ZERO),
    )
    if since is not None:
        stmt = stmt.where(R.started_at >= since)
    if until is not None:
        stmt = stmt.where(R.started_at < until)
    if operation_id is not None:
        stmt = stmt.where(R.operation_id == operation_id)
    reported, estimated, reserved = session.execute(stmt).one()
    return UsageTotals(Decimal(reported), Decimal(estimated), Decimal(reserved))


def expire_stale(session: Session, now: datetime) -> int:
    """Reservations left open (e.g. the API restarted mid-call) stay charged at their estimate."""
    result = session.execute(
        update(AgentRun).where(AgentRun.cost_status == "reserved", AgentRun.started_at < now - STALE_AFTER)
        .values(status="failed", cost_status="assumed", error_type="abandoned",
                error="The call never completed; its estimated cost stays charged.", finished_at=now)
    )
    return result.rowcount or 0


def reserve(factory: Callable[[], Session], settings: GenerationSettings, model: GenerationModel, *, kind: str,
            estimate: Decimal | None, operation_id: uuid.UUID | None = None, job_id: uuid.UUID | None = None,
            now: datetime | None = None) -> uuid.UUID:
    """Records the call before it is made. Cloud calls (estimate given) must fit the per-generation cap (together with
    this operation's earlier calls) and the monthly budget; concurrent reservations are serialized by BUDGET_LOCK,
    so they can't overspend together. Local calls (estimate None) cost nothing and are only recorded. ChatGPT plan
    calls cost no USD but must fit the daily request ceiling (serialized by SUBSCRIPTION_LOCK, counted and recorded in
    one transaction, so concurrent calls can't pass it together)."""
    now = now or datetime.now(timezone.utc)
    estimate = None if estimate is None else ceil_usd(estimate)
    with factory() as session, session.begin():
        if model.subscription:
            session.execute(select(func.pg_advisory_xact_lock(SUBSCRIPTION_LOCK)))
            ceiling = settings.chatgpt.max_requests_per_day
            if subscription_requests(session, now) >= ceiling:
                raise SubscriptionLimitError(
                    f"CareerOps' daily limit of {ceiling} ChatGPT plan requests has been reached "
                    "(CHATGPT_MAX_REQUESTS_PER_DAY). It resets at midnight UTC.")
        if estimate is not None:
            session.execute(select(func.pg_advisory_xact_lock(BUDGET_LOCK)))
            expire_stale(session, now)
            operation = totals(session, operation_id=operation_id).committed if operation_id else ZERO
            if operation + estimate > settings.max_cost_per_generation_usd:
                raise CostCapExceededError(
                    f"This generation could cost up to ${operation + estimate:.4f}, above the "
                    f"${settings.max_cost_per_generation_usd} limit per generation. Choose a cheaper model.")
            start, end = month_window(now)
            month = totals(session, since=start, until=end).committed
            if month + estimate > settings.monthly_budget_usd:
                raise MonthlyBudgetExceededError(
                    f"This month's cloud budget (${settings.monthly_budget_usd}) doesn't have room for this generation "
                    f"(up to ${estimate:.4f}; ${max(settings.monthly_budget_usd - month, ZERO):.4f} left).")
        run = AgentRun(
            id=uuid.uuid4(), kind=kind, job_id=job_id, status="running", provider=model.provider, model=model.model,
            steps=0, tool_calls=[], operation_id=operation_id, started_at=now,
            cost_status="none" if estimate is None else "reserved", estimated_cost_usd=estimate,
        )
        session.add(run)
        return run.id


def _cost_outcome(estimated: Decimal | None, reply: ModelReply | None, error: BaseException | None) -> tuple[str, Decimal | None]:
    if estimated is None:  # local model
        return "none", None
    if reply is not None and reply.cost_usd is not None:
        return "reported", ceil_usd(reply.cost_usd)
    if isinstance(error, ProviderError) and error.kind == "provider_http_error" and error.reply is None \
            and error.status in NOT_BILLED:
        return "none", None  # refused before any model work
    return "assumed", None  # uncertain: the provider may have billed it


def settle(factory: Callable[[], Session], run_id: uuid.UUID, *, reply: ModelReply | None,
           error: BaseException | None, now: datetime | None = None) -> str:
    """Final accounting for a reserved call. Returns the cost status."""
    now = now or datetime.now(timezone.utc)
    with factory() as session, session.begin():
        run = session.get_one(AgentRun, run_id, with_for_update=True)
        run.cost_status, run.reported_cost_usd = _cost_outcome(run.estimated_cost_usd, reply, error)
        run.status = "failed" if error is not None else "succeeded"
        run.steps = 1
        if reply is not None:
            run.input_tokens, run.output_tokens, run.provider_request_id = reply.input_tokens, reply.output_tokens, reply.response_id
        if isinstance(error, ProviderError):
            run.error_type, run.error = error.reason[:40], str(error)[:2000]
        elif error is not None:
            run.error_type, run.error = "internal_error", "Unexpected error during the model call"
        run.diagnostics = diagnostics(reply, error)
        run.finished_at = now
        return run.cost_status


def usage_summary(session: Session, settings: GenerationSettings, now: datetime | None = None) -> dict[str, Any]:
    start, end = month_window(now or datetime.now(timezone.utc))
    t = totals(session, since=start, until=end)
    return {
        "month": start.strftime("%Y-%m"),
        "monthly_budget_usd": settings.monthly_budget_usd,
        "max_cost_per_generation_usd": settings.max_cost_per_generation_usd,
        "reported_spent_usd": t.reported,
        "estimated_spent_usd": t.estimated,
        "reserved_usd": t.reserved,
        "remaining_usd": max(settings.monthly_budget_usd - t.committed, ZERO),
    }


@dataclass(frozen=True)
class MeteredReply:
    reply: ModelReply
    run_id: uuid.UUID
    data: Any = None  # the parsed JSON object when a response_format was requested


def _parse_structured(reply: ModelReply) -> Any:
    if reply.finish_reason == "length":
        raise ProviderError("truncated", "The model's output was cut off at the output limit", reason="truncated",
                            reply=reply)
    try:
        return json.loads(reply.content or "")
    except json.JSONDecodeError as exc:
        raise ProviderError("invalid_response", "The model's output wasn't valid JSON", reply=reply,
                            diagnostics={"json": "empty" if not (reply.content or "").strip() else "invalid",
                                         "json_error": exc.msg[:80], "json_error_at": exc.pos}) from None


def validation_diagnostics(exc: ValueError) -> dict[str, Any]:
    """Which fields failed and why (Pydantic paths, error types and limits), never the values: safe to store."""
    from pydantic import ValidationError

    if not isinstance(exc, ValidationError):
        return {"validation": type(exc).__name__}
    errors = []
    for e in exc.errors(include_input=False, include_url=False)[:20]:
        ctx = {k: v for k, v in (e.get("ctx") or {}).items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
        errors.append({"loc": ".".join(str(x) for x in e["loc"])[:120], "type": str(e["type"])[:60], **({"limit": ctx} if ctx else {})})
    return {"validation_errors": errors, "validation_error_count": exc.error_count()}


def diagnostics(reply: ModelReply | None, error: BaseException | None) -> dict[str, Any] | None:
    """What a structured call's outcome looked like: finish reasons, reasoning vs answer tokens, and for a failure the
    safe cause (`ProviderError.diagnostics`). No prompt or response content."""
    if reply is None and not isinstance(error, ProviderError):
        return None
    out: dict[str, Any] = {}
    if reply is not None:
        out |= {"finish_reason": reply.finish_reason, "native_finish_reason": reply.native_finish_reason,
                "completion_tokens": reply.output_tokens, "reasoning_tokens": reply.reasoning_tokens,
                "answer_chars": len(reply.content or ""), "served_by": reply.served_by}
    if isinstance(error, ProviderError):
        out |= error.diagnostics
    return {k: v for k, v in out.items() if v is not None}


def worst_case(price: pricing.ModelPrice, messages: list[dict[str, Any]], response_format: dict[str, Any] | None,
               settings: GenerationSettings) -> Decimal:
    """The estimate a cloud call is reserved at: the whole request as prompt plus every allowed output token."""
    payload = {"messages": messages, "response_format": response_format}
    return pricing.worst_case_cost(price, pricing.estimate_prompt_tokens(payload), settings.max_output_tokens)


def metered_completion(
    factory: Callable[[], Session], settings: GenerationSettings, model_id: str, messages: list[dict[str, Any]], *,
    kind: str, response_format: dict[str, Any] | None = None, operation_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None, catalog: pricing.PriceCatalog | None = None,
    provider: ModelProvider | None = None, now: datetime | None = None, validate: Callable[[Any], Any] | None = None,
) -> MeteredReply:
    """One budgeted model call with an allowlisted model. Raises UsageError subclasses (refused before any call),
    pricing.PricingUnavailableError, or ProviderError (after accounting for it). No automatic retry or fallback: a
    repair call is a new metered_completion with the same operation_id, so the whole operation stays within the cap.
    `validate(data)` checks the parsed JSON (e.g. Pydantic model_validate) and its result becomes `data`; a ValueError
    (incl. ValidationError) fails the run as "invalid_response" without echoing the output."""
    model = settings.find(model_id)
    if model is None:
        raise ModelNotAllowedError("This model isn't one of the configured generation models.")
    estimate: Decimal | None = None
    extra: dict[str, Any] | None = None
    if model.subscription:
        checked = subscription_provider(settings, model)  # refused before any reservation or call, always
        client = provider or checked
        effort = settings.chatgpt.effort_for(kind, settings.reasoning_effort)
        if effort:
            extra = {"reasoning": {"effort": effort}}  # sent only if the model advertises it
    elif not model.local:
        if not settings.cloud_configured:
            raise CloudNotConfiguredError("Cloud generation isn't configured (no OpenRouter API key).")
        price = (catalog or default_catalog()).price(model.model)  # network, before any DB work
        if response_format is not None and not price.structured_outputs:
            raise StructuredOutputUnsupportedError("This model doesn't support structured output.")
        estimate = worst_case(price, messages, response_format, settings)
        routing: dict[str, Any] = {"data_collection": "deny", "require_parameters": True,
                                   "max_price": pricing.max_price(price)}
        if settings.require_zdr:
            routing["zdr"] = True
        extra = {"provider": routing}  # no `models` list: OpenRouter never switches to another model
        if price.reasoning:  # unbounded thinking can use the whole output limit and leave no room for the answer
            # GENERATION_REASONING_EFFORT (low/medium/high/none) replaces the token budget, which some models don't honour.
            extra["reasoning"] = {"effort": settings.reasoning_effort} if settings.reasoning_effort else \
                {"max_tokens": settings.max_output_tokens // 2}
    run_id = reserve(factory, settings, model, kind=kind, estimate=estimate, operation_id=operation_id, job_id=job_id,
                     now=now)
    if not model.subscription:
        client = provider or build_generation_provider(settings, model)
    reply: ModelReply | None = None
    try:
        reply = client.complete(messages, response_format=response_format, extra=extra)
        data = _parse_structured(reply) if response_format is not None else None
        if validate is not None:
            try:
                data = validate(data)
            except ValueError as exc:
                raise ProviderError("invalid_response", "The model's output didn't match the expected structure",
                                    reply=reply, diagnostics=validation_diagnostics(exc)) from None
    except ProviderError as exc:
        settle(factory, run_id, reply=exc.reply or reply, error=exc)
        if model.subscription:
            _after_subscription_error(settings, exc)
        raise
    except Exception as exc:
        settle(factory, run_id, reply=reply, error=exc)
        # The type only: an exception's text could contain prompt or response content.
        log.error("Unexpected %s during a metered model call (run %s)", type(exc).__name__, run_id)
        raise ProviderError("internal_error", "Unexpected error during the model call") from None
    settle(factory, run_id, reply=reply, error=None)
    return MeteredReply(reply, run_id, data)


def subscription_provider(settings: GenerationSettings, model: GenerationModel) -> ChatGPTSubscriptionProvider:
    """The connected account's provider for an allowlisted chatgpt model, or a UsageError before anything is reserved
    or sent: applicant data not enabled, not connected / needs sign-in / plan usage not granted / paused, or the model
    isn't in the account's own catalog. Never another provider."""
    if not settings.chatgpt.applicant_data_enabled:
        raise SubscriptionDisabledError(
            "ChatGPT plan usage is not enabled for applicant data. OpenAI doesn't document how plan-usage prompts are "
            "retained or whether they're used for training; set CHATGPT_APPLICANT_DATA_ENABLED=true only after "
            "reviewing that.")
    account = chatgpt_account.get_account(settings.chatgpt)
    try:
        account.check_usable()
        info = account.model(model.model)
    except chatgpt_account.AccountError as exc:
        raise SubscriptionUnavailableError(str(exc)) from None
    if info is None:
        raise SubscriptionUnavailableError("This model isn't available to the connected ChatGPT account.")
    return ChatGPTSubscriptionProvider(model.model, account.access_token, deadline_seconds=settings.chatgpt.deadline_seconds,
                                       max_output_chars=settings.chatgpt.max_output_chars,
                                       reasoning_levels=info["reasoning_levels"], opener=account.opener)


def _after_subscription_error(settings: GenerationSettings, error: ProviderError) -> None:
    """An exhausted allowance pauses plan usage (never retried); a rejected session asks for a new sign-in."""
    account = chatgpt_account.get_account(settings.chatgpt)
    try:
        if error.reason == "usage_limit":
            account.pause("usage_limit")
        elif error.reason == "chatgpt_auth":
            account.require_reauth("invalid_user")
    except (OSError, chatgpt_account.AccountError):
        log.error("Couldn't record the ChatGPT account state after a %s error", error.reason)


_catalog: pricing.PriceCatalog | None = None


def default_catalog() -> pricing.PriceCatalog:
    global _catalog
    if _catalog is None:
        _catalog = pricing.PriceCatalog()
    return _catalog
