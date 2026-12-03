"""Deterministic résumé rendering from a frozen approval (Stage 2D.4C). No database, network or model: the input is an
approval's `resume` (approved wording under the recorded employers, titles, dates and schools) and `contact` (the header
copied at approval). Nothing else is read: not My Profile, not the editable draft, not the job.

One layout spec (`Layout`) feeds both formats, so DOCX and PDF show the same content in the same order. Only résumé
content is rendered: never fact ids, checks, gaps or omitted-record lists. Nothing is shortened or dropped to fit a page;
longer résumés get more pages. The same approval, renderer version and format give the same bytes: fixed dates and ids
in the metadata, no random names, and fixed ZIP timestamps. Bump RENDERER_VERSION whenever the output can change."""

import io
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

RENDERER_VERSION = "resume-render-v1"
FORMATS = ("pdf", "docx")
FONT_DIR = Path("/usr/share/fonts/truetype/liberation")  # Debian fonts-liberation2 (SIL OFL), installed in the image
FIXED_TIME = datetime(2000, 1, 1, tzinfo=timezone.utc)  # in document metadata instead of "now"
SECTION_TITLES = ("Summary", "Skills", "Experience", "Projects", "Education")


class RenderError(ValueError):
    """A user-facing reason the résumé can't be rendered in this format (never includes résumé content)."""


# --- The layout spec ---


@dataclass(frozen=True)
class Entry:
    heading: str  # employer / project / school (bold)
    detail: str | None  # job title and location / project role / degree and field
    dates: str | None
    bullets: tuple[str, ...]


@dataclass(frozen=True)
class Layout:
    name: str | None
    contact: tuple[str, ...]  # location, email, phone (plain text)
    links: tuple[tuple[str, str], ...]  # (shown text, http(s) URL)
    summary: str | None
    skills: str | None
    experience: tuple[Entry, ...]
    projects: tuple[Entry, ...]
    education: tuple[Entry, ...]

    def texts(self) -> list[str]:
        """Every string that will appear in the document."""
        out = [t for t in (self.name, self.summary, self.skills, *self.contact, *SECTION_TITLES) if t]
        out += [shown for shown, _ in self.links]
        for e in (*self.experience, *self.projects, *self.education):
            out += [t for t in (e.heading, e.detail, e.dates, *e.bullets) if t]
        return out


def _clean(value: Any) -> str | None:
    text = re.sub(r"\s+", " ", str(value)).strip() if value is not None else ""
    return text or None


def _join(*parts: Any, sep: str = ", ") -> str | None:
    return _clean(sep.join(p for p in (_clean(x) for x in parts) if p)) or None


def layout(resume: dict[str, Any], contact: dict[str, Any]) -> Layout:
    """From an approval's frozen `resume` and `contact` only. Missing optional fields simply aren't shown."""
    def entries(items: list[dict[str, Any]], detail: Any) -> tuple[Entry, ...]:
        return tuple(Entry(heading=_clean(i.get("name")) or "", detail=detail(i), dates=_clean(i.get("dates")),
                           bullets=tuple(t for b in i.get("bullets", []) if (t := _clean(b.get("text"))))) for i in items)

    links = []
    for link in contact.get("links") or []:
        url = str(link.get("url") or "")
        if re.match(r"^https?://", url):  # stored as validated http(s) URLs; anything else is never linked
            links.append((re.sub(r"^https?://(www\.)?", "", url).rstrip("/"), url))
    return Layout(
        name=_join(contact.get("preferred_name") or contact.get("first_name"), contact.get("last_name"), sep=" "),
        contact=tuple(t for t in (_join(contact.get("city"), contact.get("region"), contact.get("country")),
                                  _clean(contact.get("email")), _clean(contact.get("phone"))) if t),
        links=tuple(links),
        summary=_join(*(s.get("text") for s in resume.get("summary", [])), sep=" "),
        skills=_join(*resume.get("skills", [])),
        experience=entries(resume.get("experience", []), lambda i: _join(i.get("title"), i.get("location"))),
        projects=entries(resume.get("projects", []), lambda i: _clean(i.get("title"))),
        education=tuple(Entry(heading=_clean(e.get("institution")) or "", detail=_join(e.get("degree"), e.get("field_of_study")),
                              dates=_clean(e.get("dates")), bullets=()) for e in resume.get("education", [])),
    )


def render(fmt: str, resume: dict[str, Any], contact: dict[str, Any]) -> bytes:
    lay = layout(resume, contact)
    if fmt == "pdf":
        return _pdf(lay)
    if fmt == "docx":
        return _docx(lay)
    raise RenderError("Choose PDF or DOCX.")


def _sections(lay: Layout) -> list[tuple[str, Any]]:
    return [(title, value) for title, value in zip(SECTION_TITLES, (lay.summary, lay.skills, lay.experience, lay.projects,
                                                                     lay.education)) if value]


# --- PDF (ReportLab) ---

_FONTS_READY = False


def _register_fonts() -> None:
    global _FONTS_READY
    if _FONTS_READY:
        return
    from reportlab.lib.fonts import addMapping
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFError, TTFont
    try:
        for name, file in (("CO-Sans", "Regular"), ("CO-Sans-Bold", "Bold")):
            pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / f"LiberationSans-{file}.ttf")))
    except TTFError:
        raise RenderError("The PDF font isn't installed on this server.") from None
    addMapping("CO-Sans", 0, 0, "CO-Sans")
    addMapping("CO-Sans", 1, 0, "CO-Sans-Bold")
    _FONTS_READY = True


def _check_glyphs(lay: Layout) -> None:
    from reportlab.pdfbase import pdfmetrics
    covered = set(pdfmetrics.getFont("CO-Sans").face.charToGlyph) & set(pdfmetrics.getFont("CO-Sans-Bold").face.charToGlyph)
    missing = sorted({c for t in lay.texts() for c in t if not c.isspace() and ord(c) not in covered})
    if missing:  # refuse rather than print empty boxes or silently drop characters
        shown = " ".join(f"U+{ord(c):04X}" for c in missing[:8])
        raise RenderError(f"The PDF font can't show some characters in this résumé ({shown}). Create a DOCX instead.")


def _pdf(lay: Layout) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import (HRFlowable, KeepTogether, ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer,
                                    Table, TableStyle)

    _register_fonts()
    _check_glyphs(lay)
    base = ParagraphStyle("base", fontName="CO-Sans", fontSize=10, leading=13)
    name = ParagraphStyle("name", parent=base, fontName="CO-Sans-Bold", fontSize=18, leading=22)
    contact = ParagraphStyle("contact", parent=base, fontSize=9.5, leading=12.5, spaceAfter=4)
    section = ParagraphStyle("section", parent=base, fontName="CO-Sans-Bold", fontSize=11, leading=14, spaceBefore=9)
    left = ParagraphStyle("left", parent=base)
    right = ParagraphStyle("right", parent=base, alignment=TA_RIGHT)
    bullet = ParagraphStyle("bullet", parent=base, leading=12.5)

    margin = 0.6 * inch
    width = LETTER[0] - 2 * margin - 12  # the page frame keeps 6 pt of padding on each side
    dates_width = 1.55 * inch

    def entry(e: Entry) -> Any:
        heading = f"<b>{escape(e.heading)}</b>" + (f", {escape(e.detail)}" if e.detail else "")
        head = Table([[Paragraph(heading, left), Paragraph(escape(e.dates or ""), right)]],
                     colWidths=[width - dates_width, dates_width])
        head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                  ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                                  ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))
        def bullets(items: tuple[str, ...]) -> Any:
            return ListFlowable([ListItem(Paragraph(escape(b), bullet), leftIndent=12) for b in items], bulletType="bullet",
                                start="•", leftIndent=12, bulletFontName="CO-Sans", bulletFontSize=9)
        # The heading stays with its first bullet (never alone at the foot of a page); the other bullets flow freely.
        first = [Spacer(1, 4), head] + ([bullets(e.bullets[:1])] if e.bullets else [])
        return [KeepTogether(first)] + ([bullets(e.bullets[1:])] if len(e.bullets) > 1 else [])

    story: list[Any] = []
    if lay.name:
        story.append(Paragraph(escape(lay.name), name))
    line = [escape(t) for t in lay.contact] + [
        f"<link href={quoteattr(url)} color='#1a4b8c'>{escape(shown)}</link>" for shown, url in lay.links]
    if line:
        story.append(Paragraph(" | ".join(line), contact))
    for title, value in _sections(lay):
        story += [Paragraph(escape(title.upper()), section),
                  HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#555555"), spaceBefore=1, spaceAfter=3)]
        if isinstance(value, str):
            story.append(Paragraph(escape(value), base))
        else:
            story += [part for e in value for part in entry(e)]

    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=LETTER, leftMargin=margin, rightMargin=margin, topMargin=margin,
                            bottomMargin=margin, title="Resume", author="", subject="", creator="", producer="",
                            keywords="", invariant=1)  # invariant: fixed creation date and document id
    doc.build(story)
    return out.getvalue()


# --- DOCX (python-docx) ---

ZIP_TIME = (1980, 1, 1, 0, 0, 0)
DROP_PARTS = re.compile(r"^(docProps/thumbnail\.\w+|docProps/app\.xml|customXml/.*)$")  # template leftovers
DROP_RELS = ("/thumbnail", "/extended-properties", "/customXml")


def _docx(lay: Layout) -> bytes:
    import docx
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.shared import Inches, Pt, RGBColor

    d = docx.Document()
    sec = d.sections[0]
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    sec.left_margin = sec.right_margin = sec.top_margin = sec.bottom_margin = Inches(0.6)
    text_width = Inches(8.5 - 1.2)

    normal = d.styles["Normal"]
    normal.font.name, normal.font.size = "Arial", Pt(10)
    normal.paragraph_format.space_after, normal.paragraph_format.space_before = Pt(0), Pt(0)
    normal.paragraph_format.line_spacing = 1.08
    heading = d.styles["Heading 1"]
    heading.font.name, heading.font.size, heading.font.bold = "Arial", Pt(11), True
    heading.font.color.rgb = RGBColor(0, 0, 0)
    heading.paragraph_format.space_before, heading.paragraph_format.space_after = Pt(9), Pt(3)
    heading.paragraph_format.keep_with_next = True
    border = OxmlElement("w:pBdr")  # a thin rule under each section heading
    bottom = OxmlElement("w:bottom")
    for k, v in (("val", "single"), ("sz", "4"), ("space", "1"), ("color", "555555")):
        bottom.set(qn(f"w:{k}"), v)
    border.append(bottom)
    heading.element.get_or_add_pPr().append(border)
    for style in (normal, heading, d.styles["List Bullet"]):  # the same font for every script
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            fonts.set(qn(attr), "Arial")
        for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:cstheme", "w:eastAsiaTheme"):
            fonts.attrib.pop(qn(attr), None)

    def hyperlink(paragraph: Any, url: str, shown: str) -> None:
        link = OxmlElement("w:hyperlink")
        link.set(qn("r:id"), paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True))
        run = OxmlElement("w:r")
        props = OxmlElement("w:rPr")
        color, underline = OxmlElement("w:color"), OxmlElement("w:u")
        color.set(qn("w:val"), "1A4B8C")
        underline.set(qn("w:val"), "single")
        props.extend([color, underline])
        text = OxmlElement("w:t")
        text.text = shown
        text.set(qn("xml:space"), "preserve")
        run.extend([props, text])
        link.append(run)
        paragraph._p.append(link)

    if lay.name:
        run = d.add_paragraph().add_run(lay.name)
        run.bold, run.font.size = True, Pt(18)
    if lay.contact or lay.links:
        p = d.add_paragraph()
        p.paragraph_format.space_after = Pt(4)
        items: list[tuple[str, str | None]] = [(t, None) for t in lay.contact] + [(s, u) for s, u in lay.links]
        for i, (shown, url) in enumerate(items):
            if i:
                p.add_run(" | ").font.size = Pt(9.5)
            if url:
                hyperlink(p, url, shown)
            else:
                p.add_run(shown).font.size = Pt(9.5)
    for title, value in _sections(lay):
        d.add_paragraph(title.upper(), style="Heading 1")
        if isinstance(value, str):
            d.add_paragraph(value)
            continue
        for e in value:
            p = d.add_paragraph()
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.keep_with_next = bool(e.bullets)
            p.paragraph_format.tab_stops.add_tab_stop(text_width, WD_TAB_ALIGNMENT.RIGHT)
            p.add_run(e.heading).bold = True
            if e.detail:
                p.add_run(f", {e.detail}")
            if e.dates:
                p.add_run(f"\t{e.dates}")
            for b in e.bullets:
                d.add_paragraph(b, style="List Bullet")

    core = d.core_properties
    core.author = core.comments = core.subject = core.keywords = core.category = core.last_modified_by = ""
    core.title, core.revision = "Resume", 1
    core.created = core.modified = FIXED_TIME.replace(tzinfo=None)
    raw = io.BytesIO()
    d.save(raw)
    return _repack(raw.getvalue())


def _repack(data: bytes) -> bytes:
    """Same parts with fixed timestamps, minus the template's thumbnail, bibliography items and app properties (and
    their relationships / content types), so the file holds only this résumé and is byte-reproducible."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            if DROP_PARTS.match(info.filename):
                continue
            body = src.read(info.filename)
            if info.filename.endswith(".rels"):
                body = re.sub(rb"<Relationship [^>]*Type=\"[^\"]*(?:" + b"|".join(re.escape(r.encode()) for r in DROP_RELS)
                              + rb")\"[^>]*/>", b"", body)
            elif info.filename == "[Content_Types].xml":
                body = re.sub(rb"<Override PartName=\"/(?:docProps/app\.xml|customXml/[^\"]*)\"[^>]*/>", b"", body)
            entry = zipfile.ZipInfo(info.filename, date_time=ZIP_TIME)
            entry.compress_type, entry.external_attr, entry.create_system = zipfile.ZIP_DEFLATED, 0o600 << 16, 3
            dst.writestr(entry, body)
    return out.getvalue()
