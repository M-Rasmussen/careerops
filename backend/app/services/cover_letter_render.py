"""cover-letter-render-v1: a traditional one-column business letter in the résumé template's typography (resume-render-v4:
Carlito, the same name size, contact line and navy rule), from an approval's frozen letter and contact details only.
PDF only (the authoritative format; no DOCX). Top to bottom: name, contact line (measured like the résumé's), rule,
date, recipient (Hiring Team, company), "Re: position", greeting, the body paragraphs, closing and the name. Contact
details are added here, never sent to the writer. Nothing is shortened: a longer letter gets more pages. The same input
gives the same bytes. Bump RENDERER_VERSION whenever the output can change."""

import io
from dataclasses import replace
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from app.services import resume_render_v4 as v4
from app.services.resume_render import RenderError, _clean

RENDERER_VERSION = "cover-letter-render-v1"
DESIGN = replace(v4.DESIGN, margins=(0.9, 0.75))  # a letter's wider margins; everything else as the résumé
BODY = (10.5, 14.5)  # body size, leading
PARAGRAPH_SPACE = 9
RECIPIENT = "Hiring Team"
GREETING = "Dear Hiring Manager,"
CLOSING = "Sincerely,"


def _check_glyphs(texts: list[str]) -> None:
    from reportlab.pdfbase import pdfmetrics
    covered = set.intersection(*(set(pdfmetrics.getFont(f"CO4-{DESIGN.font}{s}").face.charToGlyph) for s in ("", "-Bold")))
    missing = sorted({c for t in texts for c in t if not c.isspace() and ord(c) not in covered})
    if missing:  # refuse rather than print empty boxes or silently drop characters
        shown = " ".join(f"U+{ord(c):04X}" for c in missing[:8])
        raise RenderError(f"The PDF font can't show some characters in this cover letter ({shown}). Edit them out first.")


def render(fmt: str, letter: dict[str, Any], contact: dict[str, Any]) -> bytes:
    if fmt != "pdf":
        raise RenderError("Cover letters are created as PDF.")
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import HRFlowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer

    d = DESIGN
    head = v4.layout({}, contact)  # the résumé header: name and contact items
    name = head.name or ""
    paragraphs = [p for p in (_clean(t) for t in letter.get("paragraphs") or []) if p]
    company, position, on = _clean(letter.get("company")), _clean(letter.get("position")), _clean(letter.get("date"))
    v4._fonts(d.font)
    _check_glyphs([name, *(s for s, _ in head.contact), *(t for t in (company, position, on) if t), *paragraphs])
    f = f"CO4-{d.font}"
    base = ParagraphStyle("base", fontName=f, fontSize=BODY[0], leading=BODY[1])
    title = ParagraphStyle("name", parent=base, fontName=f"{f}-Bold", fontSize=d.name[0], leading=d.name[1])
    contact_style = ParagraphStyle("contact", parent=base, fontSize=d.contact[0], leading=d.contact[1], spaceBefore=1)
    body = ParagraphStyle("body", parent=base, spaceAfter=PARAGRAPH_SPACE)

    def link(url: str, shown: str) -> str:
        return f"<link href={quoteattr(url)} color={quoteattr(d.accent)}>{escape(shown)}</link>"

    story: list[Any] = []
    if name:
        story.append(Paragraph(escape(name), title))
    if head.contact:
        story.append(Paragraph(v4.SEP.join(link(u, s) if u else escape(s) for s, u in v4.contact_line(head, d)),
                               contact_style))
    story += [HRFlowable(width="100%", thickness=d.rule[0], color=colors.HexColor(d.rule[1]), spaceBefore=4,
                         spaceAfter=0), Spacer(1, 16)]
    if on:
        story += [Paragraph(escape(on), base), Spacer(1, 12)]
    story.append(Paragraph(escape(RECIPIENT), base))
    if company:
        story.append(Paragraph(escape(company), base))
    if position:
        story += [Spacer(1, 10), Paragraph(f"<b>Re: {escape(position)}</b>", base)]
    story += [Spacer(1, 12), Paragraph(escape(GREETING), body)]
    story += [Paragraph(escape(p), body) for p in paragraphs]
    story.append(KeepTogether([Spacer(1, 3), Paragraph(escape(CLOSING), base), Spacer(1, 22),
                               *([Paragraph(escape(name), base)] if name else [])]))
    out = io.BytesIO()
    margin_x, margin_y = d.margins[0] * inch, d.margins[1] * inch
    SimpleDocTemplate(out, pagesize=LETTER, leftMargin=margin_x, rightMargin=margin_x, topMargin=margin_y,
                      bottomMargin=margin_y, title="Cover Letter", author="", subject="", creator="", producer="",
                      keywords="", invariant=1).build(story)  # invariant: fixed creation date and document id
    return out.getvalue()
