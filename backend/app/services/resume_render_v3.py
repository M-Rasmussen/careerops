"""resume-render-v3: resume-render-v2's single-column, ATS-friendly layout, made compact for resume-draft-v7 (the
applicant's own résumé is the formatting baseline): 0.5" margins, tighter line and section spacing, and concise project
headings (the project name, then its links; no role or dates). Same sections, font, glyph check and deterministic
output as v2, which stays unchanged for every earlier approval."""

from typing import Any

from app.services.resume_render import RenderError
from app.services.resume_render_v2 import Style, _docx, _pdf, layout

RENDERER_VERSION = "resume-render-v3"
STYLE = Style(margin=0.5, base=(10, 12), name=(16, 19), contact=(9.5, 11.5, 1), section=(10.5, 12.5, 5),
              group=(9.5, 11.5, 1), bullet_leading=11.8, links=(9.5, 11.5), entry_space=2, rule=(1, 2),
              docx_line_spacing=1.0, docx_heading=(5, 2), docx_group_before=1)


def render(fmt: str, resume: dict[str, Any], contact: dict[str, Any]) -> bytes:
    lay = layout(resume, contact, concise_projects=True)
    if fmt == "pdf":
        return _pdf(lay, STYLE)
    if fmt == "docx":
        return _docx(lay, STYLE)
    raise RenderError("Choose PDF or DOCX.")
