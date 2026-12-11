"""resume-render-v2 (Stage 2D.5C): the structured résumé of a resume-draft-v5 approval, as PDF (ReportLab) and DOCX
(python-docx), from the approval's frozen `resume` and `contact` only. resume-render-v1 (resume_render.py) is unchanged
and keeps rendering earlier approvals; only its font, glyph and ZIP helpers are reused here.

Layout (one spec for both formats, compact and ATS-friendly: one column, real text, no images or text boxes):
name and contact line; SUMMARY (one paragraph); TECHNICAL SKILLS ("Category: a, b, c" lines); PROFESSIONAL EXPERIENCE
(employer — title, location, right-aligned dates; the applicant's client/context headings exactly as written, each over
its bullets); PROJECTS (name — role, dates, labelled repository / live demo / other links, bullets); EDUCATION
(institution — degree, field, graduation date). Nothing is shortened or dropped to fit a page: a longer résumé gets more
pages. The same approval and format give the same bytes. Bump RENDERER_VERSION whenever the output can change."""

import io
import re
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from app.services.resume_render import FIXED_TIME, RenderError, _check_glyphs, _clean, _join, _register_fonts, _repack

RENDERER_VERSION = "resume-render-v2"
SECTION_TITLES = ("Summary", "Technical Skills", "Professional Experience", "Projects", "Education")
LINK_LABELS = {"repository": "GitHub", "demo": "Live demo", "link": "Link"}


@dataclass(frozen=True)
class Style:
    """Sizes and spacing in points (margins in inches). The defaults are resume-render-v2's exact values; a renderer
    that changes any of them has its own RENDERER_VERSION (resume_render_v3)."""

    margin: float = 0.55
    base: tuple[float, float] = (10, 12.5)  # font size, leading
    name: tuple[float, float] = (17, 21)
    contact: tuple[float, float, float] = (9.5, 12, 2)  # size, leading, space after
    section: tuple[float, float, float] = (10.5, 13, 7)  # size, leading, space before
    group: tuple[float, float, float] = (9.5, 12, 2)
    bullet_leading: float = 12
    links: tuple[float, float] = (9.5, 12)
    entry_space: float = 3  # above each job / project / school
    rule: tuple[float, float] = (1, 3)  # space before / after the line under a section title
    docx_line_spacing: float = 1.05
    docx_heading: tuple[float, float] = (7, 3)  # space before / after a section title
    docx_group_before: float = 2


V2_STYLE = Style()


@dataclass(frozen=True)
class Group:
    heading: str | None  # the applicant's own client/context heading; None = bullets without one
    bullets: tuple[str, ...]


@dataclass(frozen=True)
class Job:
    heading: str  # employer / project / school
    detail: str | None  # title and location / role / degree and field
    dates: str | None
    groups: tuple[Group, ...] = ()
    links: tuple[tuple[str, str, str], ...] = ()  # (label, shown text, http(s) URL)


@dataclass(frozen=True)
class Layout:
    name: str | None
    contact: tuple[str, ...]
    links: tuple[tuple[str, str], ...]  # header links: (shown text, URL)
    summary: str | None
    skills: tuple[tuple[str, str], ...]  # (category, "a, b, c")
    experience: tuple[Job, ...]
    projects: tuple[Job, ...]
    education: tuple[Job, ...]

    def texts(self) -> list[str]:
        """Every string that will appear in the document (for the PDF font check)."""
        out = [t for t in (self.name, self.summary, *self.contact, *SECTION_TITLES) if t]
        out += [shown for shown, _ in self.links] + [t for pair in self.skills for t in pair]
        for j in (*self.experience, *self.projects, *self.education):
            out += [t for t in (j.heading, j.detail, j.dates) if t]
            out += [t for g in j.groups for t in (g.heading, *g.bullets) if t]
            out += [t for link in j.links for t in link[:2]]
        return out


def _shown(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url).rstrip("/")


def _http(url: Any) -> str | None:
    url = str(url or "")
    return url if re.match(r"^https?://", url) else None  # stored as validated http(s) URLs; anything else isn't linked


def _graduation(dates: str | None) -> str | None:
    """The graduation (end) part of an education date range ("Sep 2017 – May 2021" -> "May 2021"), as recorded."""
    text = _clean(dates)
    return text.split(" – ")[-1] if text else None


def _groups(item: dict[str, Any]) -> tuple[Group, ...]:
    groups = item.get("groups")
    if groups is None:  # no groups recorded (not a v5 resume): one plain list
        groups = [{"heading": None, "bullets": item.get("bullets", [])}]
    out = []
    for g in groups:
        bullets = tuple(t for b in g.get("bullets", []) if (t := _clean(b.get("text"))))
        if bullets:
            out.append(Group(_clean(g.get("heading")), bullets))
    return tuple(out)


def layout(resume: dict[str, Any], contact: dict[str, Any], concise_projects: bool = False) -> Layout:
    """From an approval's frozen `resume` and `contact` only. Missing optional fields simply aren't shown.
    `concise_projects`: a project's heading is its name only (its links follow on the next line), without role or dates."""
    header_links = tuple((_shown(url), url) for link in contact.get("links") or [] if (url := _http(link.get("url"))))
    skills = tuple((c, s) for g in resume.get("skill_groups") or []
                   if (c := _clean(g.get("category"))) and (s := _join(*g.get("skills", []))))
    if not skills and resume.get("skills"):
        skills = (("Skills", _join(*resume["skills"]) or ""),)

    def job(i: dict[str, Any], detail: str | None, dated: bool = True) -> Job:
        links = tuple((LINK_LABELS.get(link.get("kind"), "Link"), _shown(url), url) for link in i.get("links") or []
                      if (url := _http(link.get("url"))))
        return Job(_clean(i.get("name")) or "", detail, _clean(i.get("dates")) if dated else None, _groups(i), links)

    return Layout(
        name=_join(contact.get("preferred_name") or contact.get("first_name"), contact.get("last_name"), sep=" "),
        contact=tuple(t for t in (_join(contact.get("city"), contact.get("region"), contact.get("country")),
                                  _clean(contact.get("email")), _clean(contact.get("phone"))) if t),
        links=header_links,
        summary=_join(*(s.get("text") for s in resume.get("summary", [])), sep=" "),
        skills=skills,
        experience=tuple(job(i, _join(i.get("title"), i.get("location"))) for i in resume.get("experience", [])),
        projects=tuple(job(i, None if concise_projects else _clean(i.get("title")), dated=not concise_projects)
                       for i in resume.get("projects", [])),
        education=tuple(Job(_clean(e.get("institution")) or "", _join(e.get("degree"), e.get("field_of_study")),
                            _graduation(e.get("dates"))) for e in resume.get("education", [])),
    )


def render(fmt: str, resume: dict[str, Any], contact: dict[str, Any]) -> bytes:
    lay = layout(resume, contact)
    if fmt == "pdf":
        return _pdf(lay)
    if fmt == "docx":
        return _docx(lay)
    raise RenderError("Choose PDF or DOCX.")


def page_count(resume: dict[str, Any], contact: dict[str, Any]) -> int:
    """Pages of the PDF these exact rules produce (nothing stored)."""
    from pypdf import PdfReader
    return len(PdfReader(io.BytesIO(render("pdf", resume, contact))).pages)


def _sections(lay: Layout) -> list[tuple[str, Any]]:
    return [(t, v) for t, v in zip(SECTION_TITLES, (lay.summary, lay.skills, lay.experience, lay.projects, lay.education)) if v]


def _heading(j: Job, sep: str = " — ") -> tuple[str, str | None]:
    return j.heading, (f"{sep}{j.detail}" if j.detail else None)


# --- PDF ---


def _pdf(lay: Layout, st: Style = V2_STYLE) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import (HRFlowable, KeepTogether, ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer,
                                    Table, TableStyle)

    _register_fonts()
    _check_glyphs(lay)
    base = ParagraphStyle("base", fontName="CO-Sans", fontSize=st.base[0], leading=st.base[1])
    name = ParagraphStyle("name", parent=base, fontName="CO-Sans-Bold", fontSize=st.name[0], leading=st.name[1])
    contact = ParagraphStyle("contact", parent=base, fontSize=st.contact[0], leading=st.contact[1], spaceAfter=st.contact[2])
    section = ParagraphStyle("section", parent=base, fontName="CO-Sans-Bold", fontSize=st.section[0], leading=st.section[1],
                             spaceBefore=st.section[2])
    skill = ParagraphStyle("skill", parent=base, leftIndent=12, firstLineIndent=-12)  # long lines wrap under the list
    group = ParagraphStyle("group", parent=base, fontName="CO-Sans-Bold", fontSize=st.group[0], leading=st.group[1],
                           spaceBefore=st.group[2])
    right = ParagraphStyle("right", parent=base, alignment=TA_RIGHT)
    bullet = ParagraphStyle("bullet", parent=base, leading=st.bullet_leading)
    link_style = ParagraphStyle("links", parent=base, fontSize=st.links[0], leading=st.links[1])

    margin = st.margin * inch
    width = LETTER[0] - 2 * margin - 12  # the page frame keeps 6 pt of padding on each side
    dates_width = 1.45 * inch

    def head(j: Job) -> Any:
        title, detail = _heading(j)
        t = Table([[Paragraph(f"<b>{escape(title)}</b>{escape(detail or '')}", base), Paragraph(escape(j.dates or ""), right)]],
                  colWidths=[width - dates_width, dates_width])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))
        return t

    def bullets(items: tuple[str, ...]) -> Any:
        return ListFlowable([ListItem(Paragraph(escape(b), bullet), leftIndent=12) for b in items], bulletType="bullet",
                            start="•", leftIndent=12, bulletFontName="CO-Sans", bulletFontSize=9)

    def entry(j: Job) -> list[Any]:
        """A heading never ends a page alone: it stays with its links, first group heading and first bullet."""
        first: list[Any] = [Spacer(1, st.entry_space), head(j)]
        if j.links:
            first.append(Paragraph(" | ".join(f"{escape(label)}: <link href={quoteattr(url)} color='#1a4b8c'>"
                                              f"{escape(shown)}</link>" for label, shown, url in j.links), link_style))
        rest: list[Any] = []
        for n, g in enumerate(j.groups):
            block = ([Paragraph(escape(g.heading), group)] if g.heading else []) + [bullets(g.bullets[:1])]
            if n == 0:
                first += block
            else:
                rest.append(KeepTogether(block))
            if len(g.bullets) > 1:
                rest.append(bullets(g.bullets[1:]))
        return [KeepTogether(first)] + rest

    story: list[Any] = []
    if lay.name:
        story.append(Paragraph(escape(lay.name), name))
    line = [escape(t) for t in lay.contact] + [
        f"<link href={quoteattr(url)} color='#1a4b8c'>{escape(shown)}</link>" for shown, url in lay.links]
    if line:
        story.append(Paragraph(" | ".join(line), contact))
    for title, value in _sections(lay):
        story += [Paragraph(escape(title.upper()), section),
                  HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#555555"), spaceBefore=st.rule[0],
                             spaceAfter=st.rule[1])]
        if isinstance(value, str):
            story.append(Paragraph(escape(value), base))
        elif title == "Technical Skills":
            story += [Paragraph(f"<b>{escape(c)}:</b> {escape(s)}", skill) for c, s in value]
        else:
            story += [part for j in value for part in entry(j)]

    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=LETTER, leftMargin=margin, rightMargin=margin, topMargin=margin,
                            bottomMargin=margin, title="Resume", author="", subject="", creator="", producer="",
                            keywords="", invariant=1)  # invariant: fixed creation date and document id
    doc.build(story)
    return out.getvalue()


# --- DOCX ---


def _docx(lay: Layout, st: Style = V2_STYLE) -> bytes:
    import docx
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    d = docx.Document()
    sec = d.sections[0]
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    sec.left_margin = sec.right_margin = sec.top_margin = sec.bottom_margin = Inches(st.margin)
    text_width = Inches(8.5 - 2 * st.margin)

    normal = d.styles["Normal"]
    normal.font.name, normal.font.size = "Arial", Pt(st.base[0])
    normal.paragraph_format.space_after, normal.paragraph_format.space_before = Pt(0), Pt(0)
    normal.paragraph_format.line_spacing = st.docx_line_spacing
    heading = d.styles["Heading 1"]
    heading.font.name, heading.font.size, heading.font.bold = "Arial", Pt(st.section[0]), True
    heading.font.color.rgb = RGBColor(0, 0, 0)
    heading.paragraph_format.space_before, heading.paragraph_format.space_after = Pt(st.docx_heading[0]), Pt(st.docx_heading[1])
    heading.paragraph_format.keep_with_next = True
    sub = d.styles["Heading 2"]  # client/context headings: a real heading style, so ATS parsers and screen readers see it
    sub.font.name, sub.font.size, sub.font.bold, sub.font.italic = "Arial", Pt(st.group[0]), True, False
    sub.font.color.rgb = RGBColor(0, 0, 0)
    sub.paragraph_format.space_before, sub.paragraph_format.space_after = Pt(st.docx_group_before), Pt(0)
    sub.paragraph_format.keep_with_next = True
    border = OxmlElement("w:pBdr")  # a thin rule under each section heading
    bottom = OxmlElement("w:bottom")
    for k, v in (("val", "single"), ("sz", "4"), ("space", "1"), ("color", "555555")):
        bottom.set(qn(f"w:{k}"), v)
    border.append(bottom)
    heading.element.get_or_add_pPr().append(border)
    for style in (normal, heading, sub, d.styles["List Bullet"]):  # the same font for every script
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

    def small(p: Any, text: str) -> None:
        p.add_run(text).font.size = Pt(st.links[0])

    if lay.name:
        run = d.add_paragraph().add_run(lay.name)
        run.bold, run.font.size = True, Pt(st.name[0])
    if lay.contact or lay.links:
        p = d.add_paragraph()
        p.paragraph_format.space_after = Pt(st.contact[2])
        items: list[tuple[str, str | None]] = [(t, None) for t in lay.contact] + [(s, u) for s, u in lay.links]
        for i, (shown, url) in enumerate(items):
            if i:
                small(p, " | ")
            hyperlink(p, url, shown) if url else small(p, shown)
    for title, value in _sections(lay):
        d.add_paragraph(title.upper(), style="Heading 1")
        if isinstance(value, str):
            d.add_paragraph(value)
            continue
        if title == "Technical Skills":
            for c, s in value:
                p = d.add_paragraph()
                p.paragraph_format.left_indent, p.paragraph_format.first_line_indent = Pt(12), Pt(-12)
                p.add_run(f"{c}:").bold = True
                p.add_run(f" {s}")
            continue
        for j in value:
            p = d.add_paragraph()
            p.paragraph_format.space_before = Pt(st.entry_space)
            p.paragraph_format.keep_with_next = bool(j.groups or j.links)
            p.paragraph_format.tab_stops.add_tab_stop(text_width, WD_TAB_ALIGNMENT.RIGHT)
            name, detail = _heading(j)
            p.add_run(name).bold = True
            if detail:
                p.add_run(detail)
            if j.dates:
                p.add_run(f"\t{j.dates}")
            if j.links:
                p = d.add_paragraph()
                p.paragraph_format.keep_with_next = bool(j.groups)
                for i, (label, shown, url) in enumerate(j.links):
                    small(p, f"{' | ' if i else ''}{label}: ")
                    hyperlink(p, url, shown)
            for g in j.groups:
                if g.heading:
                    d.add_paragraph(g.heading, style="Heading 2")
                for b in g.bullets:
                    d.add_paragraph(b, style="List Bullet")

    core = d.core_properties
    core.author = core.comments = core.subject = core.keywords = core.category = core.last_modified_by = ""
    core.title, core.revision = "Resume", 1
    core.created = core.modified = FIXED_TIME.replace(tzinfo=None)
    raw = io.BytesIO()
    d.save(raw)
    return _repack(raw.getvalue())
