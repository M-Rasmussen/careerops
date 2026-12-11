"""Read-only status of AI document generation (Stage 2D): allowlisted models, budget usage, privacy policy. Never
returns the API key or any applicant data; works without OpenRouter (local-only) and without any model configured."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.config import GenerationSettings, get_generation_settings
from app.db import get_db
from app.schemas import GenerationStatus
from app.services import ai_usage

router = APIRouter(prefix="/api/ai", tags=["ai"])


@router.get("/generation", response_model=GenerationStatus)
def generation_status(session: Session = Depends(get_db),
                      settings: GenerationSettings = Depends(get_generation_settings)) -> GenerationStatus:
    return GenerationStatus.model_validate({
        "cloud_configured": settings.cloud_configured,
        "default_model": settings.default_model,
        "writer_model": settings.writer_model,
        "assistant_model": settings.assistant_model,
        "models": [{"id": m.id, "provider": m.provider, "model": m.model, "local": m.local,
                    "available": m.local or settings.cloud_configured} for m in settings.models],
        "max_output_tokens": settings.max_output_tokens,
        "budget": ai_usage.usage_summary(session, settings),
        "privacy": {"data_collection": "deny", "zdr_required": settings.require_zdr,
                    "disclosure": ai_usage.PRIVACY_DISCLOSURE},
    })
