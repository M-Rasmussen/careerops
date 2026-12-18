"""Read-only status of AI document generation (Stage 2D): allowlisted models, budget usage, privacy policy. Never
returns the API key or any applicant data; works without OpenRouter (local-only) and without any model configured."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.config import GenerationSettings, get_generation_settings
from app.db import get_db
from app.schemas import GenerationStatus
from app.services import ai_usage, chatgpt_account

router = APIRouter(prefix="/api/ai", tags=["ai"])


def _chatgpt_ready(settings: GenerationSettings) -> bool:
    """Plan usage is offered only when enabled for applicant data, connected with plan usage granted and not paused."""
    if not settings.chatgpt.applicant_data_enabled:
        return False
    try:
        status = chatgpt_account.get_account(settings.chatgpt).status()
    except (chatgpt_account.AccountError, OSError):
        return False
    return status["plan_usage_authorized"] and not status["paused"]


@router.get("/generation", response_model=GenerationStatus)
def generation_status(session: Session = Depends(get_db),
                      settings: GenerationSettings = Depends(get_generation_settings)) -> GenerationStatus:
    return GenerationStatus.model_validate({
        "cloud_configured": settings.cloud_configured,
        "default_model": settings.default_model,
        "writer_model": settings.writer_model,
        "assistant_model": settings.assistant_model,
        "models": [{"id": m.id, "provider": m.provider, "model": m.model, "local": m.local,
                    "available": _chatgpt_ready(settings) if m.subscription else m.local or settings.cloud_configured}
                   for m in settings.models],
        "max_output_tokens": settings.max_output_tokens,
        "budget": ai_usage.usage_summary(session, settings),
        "privacy": {"data_collection": "deny", "zdr_required": settings.require_zdr,
                    "disclosure": ai_usage.PRIVACY_DISCLOSURE},
    })
