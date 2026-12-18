"""resume-render-v4: the résumé template of resume-draft-v10 / resume-revise-v4 drafts (`resume_documents.renderer_for`;
earlier drafts keep v1-v3, so historical documents never change). A professional single-column résumé from an
approval's frozen `resume` and `contact` only, in one design (`DESIGN`, "modern technical"). The PDF (ReportLab) is
the authoritative format: preview, page count and `measure()` all come from it; the DOCX (python-docx) is a secondary
export with the same content, and its pagination in Word isn't guaranteed to match.

What it adds over v3 (deterministic, no model involved):
- Employment headings from structured fields: "Employer — Title (Contract)". The designation comes from the job's
  employment type as recorded in My Profile and frozen with the draft (`employment_type`); it's shown only for types
  worth stating (contract, contract-to-hire, freelance, part-time, temporary, internship), never inferred, and not
  repeated when the title already says it. A promotion arrow in a title ("Analyst → Senior Analyst") is shown as text
  ("Analyst to Senior Analyst"); the stored title is unchanged (`display_title`, `job_heading`).
- Clickable email (mailto), phone and links: "linkedin.com/in/x" in the header; projects show their repository /
  other URLs as written ("github.com/owner/repo") and "Live demo", on the heading line when they fit, else below it,
  with the project's recorded dates on the right (no role).
- Hanging bullet indentation (wrapped lines align with the text), right-aligned dates sized to their text, headings
  kept with their first content across page breaks.
- `measure()`: pages, the content area, the height used on the last page and what remains (the integration point for
  measured layout decisions later; nothing here changes content to fit).
Font: Carlito (SIL OFL, metrics of Calibri), embedded in the PDF; the DOCX names Calibri, which Word has, with the
same metrics. Nothing is shortened or dropped: a longer résumé
gets more pages. The same input gives the same bytes. Bump RENDERER_VERSION whenever the output can change."""

import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from app.services.resume_render import FIXED_TIME, RenderError, _clean, _join, _repack
from app.services.resume_render_v2 import Group, _graduation, _groups, _http, _shown

RENDERER_VERSION = "resume-render-v4"
FONT_DIR = Path("/usr/share/fonts/truetype/crosextra")  # Debian fonts-crosextra-carlito
SECTIONS = ("Summary", "Technical Skills", "Professional Experience", "Projects", "Education")
LINK_LABELS = {"demo": "Live demo"}  # other project links show their address


# --- Structured headings ---

_ARROW = re.compile(r"\s*(?:→|⟶|➔|➜|➝|->|=>)\s*")
# Employment types worth stating on a résumé -> (shown label, a word that means the title already says it).
_TYPES = {"contract": ("Contract", "contract"), "contractor": ("Contract", "contract"),
          "contract-to-hire": ("Contract-to-hire", "contract"), "contract to hire": ("Contract-to-hire", "contract"),
          "freelance": ("Freelance", "freelanc"), "freelancer": ("Freelance", "freelanc"),
          "part-time": ("Part-time", "part"), "part time": ("Part-time", "part"),
          "temporary": ("Temporary", "tempor"), "temp": ("Temporary", "tempor"),
          "internship": ("Internship", "intern"), "intern": ("Internship", "intern")}


def display_title(title: Any) -> str | None:
    """A job title as shown: a promotion arrow becomes " to " ("Analyst → Senior Analyst" -> "Analyst to Senior
    Analyst"). The stored title isn't changed."""
    text = _clean(title)
    return _clean(_ARROW.sub(" to ", text)) if text else None


def designation(employment_type: Any, title: Any) -> str | None:
    """"Contract" etc. for a recorded employment type worth stating; None for full-time / unknown / other types, or when
    the title already says it."""
    known = _TYPES.get((_clean(employment_type) or "").casefold())
    if known is None:
        return None
    label, root = known
    return None if root in (_clean(title) or "").casefold() else label


def job_heading(section: dict[str, Any]) -> tuple[str, str | None]:
    """(employer, "Title (Contract)") for an assembled résumé job, from its structured fields only."""
    title = display_title(section.get("title"))
    label = designation(section.get("employment_type"), section.get("title"))
    detail = _join(title, f"({label})" if label else None, sep=" ")
    return _clean(section.get("name")) or "", detail


def heading_text(section: dict[str, Any]) -> str:
    """The heading line as it reads in this renderer (for checking requests about a job's heading)."""
    employer, detail = job_heading(section)
    return _join(employer, detail, _clean(section.get("location")), _clean(section.get("dates")), sep=" — ") or ""


# --- The design ---


@dataclass(frozen=True)
class Design:
    font: str  # embedded in the PDF
    docx_font: str  # the font Word has with the same metrics
    margins: tuple[float, float]  # inches: left/right, top/bottom
    base: tuple[float, float]  # body size, leading (points)
    name: tuple[float, float]
    contact: tuple[float, float]
    section: tuple[float, float, float, float]  # size, leading, space before, space after the rule
    section_color: str
    rule: tuple[float, str]  # thickness, color
    entry_space: float  # above each job / project / school
    group: tuple[float, float]  # client heading size (bold italic), space before
    bullet_indent: float  # where wrapped bullet text aligns (at least what the bullet glyph needs)
    bullet_space: float  # between bullets
    accent: str  # link color


DESIGN = Design(font="Carlito", docx_font="Calibri", margins=(0.6, 0.5), base=(10.5, 12.5), name=(20, 23),
                contact=(10, 12.5), section=(11, 13, 6, 3), section_color="#1F3A5F", rule=(0.75, "#1F3A5F"),
                entry_space=4, group=(10.5, 2.5), bullet_indent=11, bullet_space=1, accent="#1F4E8C")


# --- Layout (shared by both formats) ---


@dataclass(frozen=True)
class Entry:
    heading: str
    detail: str | None  # title (designation), location / degree, field
    right: str | None  # dates
    groups: tuple[Group, ...] = ()
    links: tuple[tuple[str, str], ...] = ()  # (shown, URL): projects


@dataclass(frozen=True)
class Layout:
    name: str | None
    contact: tuple[tuple[str, str | None], ...]  # (shown, URL or None)
    summary: str | None
    skills: tuple[tuple[str, str], ...]
    experience: tuple[Entry, ...]
    projects: tuple[Entry, ...]
    education: tuple[Entry, ...]

    def texts(self) -> list[str]:
        out = [t for t in (self.name, self.summary, *SECTIONS) if t] + [s for s, _ in self.contact]
        out += [t for pair in self.skills for t in pair]
        for e in (*self.experience, *self.projects, *self.education):
            out += [t for t in (e.heading, e.detail, e.right) if t] + [label for label, _ in e.links]
            out += [t for g in e.groups for t in (g.heading, *g.bullets) if t]
        return out


def _dates(dates: Any) -> str | None:
    """A recorded date range as shown; a range that starts and ends in the same month reads as that month."""
    text = _clean(dates)
    if text and len(parts := text.split(" – ")) == 2 and parts[0] == parts[1]:
        return parts[0]
    return text


def _short(url: str) -> str:
    """A link's shown text: no scheme, "www.", query or trailing slash ("linkedin.com/in/x")."""
    return re.sub(r"[?#].*$", "", _shown(url)).rstrip("/")


def layout(resume: dict[str, Any], contact: dict[str, Any]) -> Layout:
    email = _clean(contact.get("email"))
    phone = _clean(contact.get("phone"))
    items: list[tuple[str, str | None]] = []
    if place := _join(contact.get("city"), contact.get("region")):
        items.append((place, None))
    if email:
        items.append((email, f"mailto:{email}"))
    if phone:
        items.append((phone, f"tel:{re.sub(r'[^0-9+]', '', phone)}"))
    items += [(_short(url), url) for link in contact.get("links") or [] if (url := _http(link.get("url")))]
    skills = tuple((c, s) for g in resume.get("skill_groups") or []
                   if (c := _clean(g.get("category"))) and (s := _join(*g.get("skills", []))))
    if not skills and resume.get("skills"):
        skills = (("Skills", _join(*resume["skills"]) or ""),)

    def job(i: dict[str, Any]) -> Entry:
        employer, detail = job_heading(i)
        return Entry(employer, _join(detail, i.get("location")), _clean(i.get("dates")), _groups(i))

    def project(i: dict[str, Any]) -> Entry:
        links = tuple((LINK_LABELS.get(link.get("kind")) or _short(url), url) for link in i.get("links") or []
                      if (url := _http(link.get("url"))))
        return Entry(_clean(i.get("name")) or "", None, _dates(i.get("dates")), _groups(i), links)

    return Layout(
        name=_join(contact.get("preferred_name") or contact.get("first_name"), contact.get("last_name"), sep=" "),
        contact=tuple(items),
        summary=_join(*(s.get("text") for s in resume.get("summary", [])), sep=" "),
        skills=skills,
        experience=tuple(job(i) for i in resume.get("experience", [])),
        projects=tuple(project(i) for i in resume.get("projects", [])),
        education=tuple(Entry(_clean(e.get("institution")) or "", _join(e.get("degree"), e.get("field_of_study")),
                              _graduation(e.get("dates"))) for e in resume.get("education", [])),
    )


SEP = "  |  "
SKILL_SEP = "   |   "
LINK_SEP = " · "
_SITES = {"linkedin.com": "LinkedIn", "github.com": "GitHub", "gitlab.com": "GitLab"}


def contact_line(lay: Layout, d: Design = DESIGN) -> tuple[tuple[str, str | None], ...]:
    """The header's contact items, on one line when possible: links show their address ("linkedin.com/in/x"); when the
    line wouldn't fit the text width at the design's contact size, web links show the site's name instead ("LinkedIn",
    "GitHub"; same destination). Measured with the PDF font, so the DOCX makes the same choice."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    _fonts(d.font)
    width = (8.5 - 2 * d.margins[0]) * 72 - 12

    def fits(items: tuple[tuple[str, str | None], ...]) -> bool:
        return stringWidth(SEP.join(s for s, _ in items), f"CO4-{d.font}", d.contact[0]) <= width

    items = list(lay.contact)
    # Longest web link first, one at a time, until the line fits (at most one pass over the links).
    for i in sorted((i for i, (_, u) in enumerate(items) if u and u.startswith("http")), key=lambda i: -len(items[i][0])):
        if fits(tuple(items)):
            break
        host = items[i][0].split("/")[0]
        items[i] = (next((name for site, name in _SITES.items() if host.endswith(site)), host), items[i][1])
    return tuple(items)


def skill_lines(lay: Layout, d: Design = DESIGN) -> list[list[tuple[str, str]]]:
    """Technical skills, one category per line; consecutive categories share a line when the whole line fits the text
    width (never reordered or abbreviated)."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    _fonts(d.font)
    width = (8.5 - 2 * d.margins[0]) * 72 - 12

    def size(line: list[tuple[str, str]]) -> float:
        return sum(stringWidth(f"{c}: ", f"CO4-{d.font}-Bold", d.base[0]) + stringWidth(s, f"CO4-{d.font}", d.base[0])
                   for c, s in line) + stringWidth(SKILL_SEP, f"CO4-{d.font}", d.base[0]) * (len(line) - 1)

    lines: list[list[tuple[str, str]]] = []
    for pair in lay.skills:
        if lines and size([*lines[-1], pair]) <= width:
            lines[-1].append(pair)
        else:
            lines.append([pair])
    return lines


def links_inline(e: Entry, d: Design = DESIGN) -> bool:
    """Whether a project's links fit on its heading line ("Name  |  github.com/o/r · Live demo", dates on the right)
    without wrapping; else they get their own line below. Measured with the PDF font, so the DOCX makes the same choice."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    _fonts(d.font)
    width = (8.5 - 2 * d.margins[0]) * 72 - 12
    used = (stringWidth(e.heading, f"CO4-{d.font}-Bold", d.base[0])
            + stringWidth(SEP + LINK_SEP.join(s for s, _ in e.links), f"CO4-{d.font}", d.base[0])
            + (stringWidth(e.right, f"CO4-{d.font}", d.base[0]) + 18 if e.right else 0))  # a clear gap before dates
    return used <= width


def bullet_indent(d: Design = DESIGN) -> float:
    """Where bullet text starts, first and wrapped lines alike: the design's indent, or more when the bullet glyph plus
    ReportLab's gap after it (0.6 x its size) needs it (otherwise the first line starts later than the wrapped ones)."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    _fonts(d.font)
    size = d.base[0]
    return round(max(d.bullet_indent, 1 + stringWidth("•", f"CO4-{d.font}", size) + 0.6 * size), 2)


def _sections(lay: Layout) -> list[tuple[str, Any]]:
    values = (lay.summary, lay.skills, lay.experience, lay.projects, lay.education)
    return [(t, v) for t, v in zip(SECTIONS, values) if v]


# --- PDF ---

_REGISTERED: set[str] = set()


def _fonts(family: str) -> None:
    if family in _REGISTERED:
        return
    from reportlab.lib.fonts import addMapping
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFError, TTFont
    styles = (("", "Regular", 0, 0), ("-Bold", "Bold", 1, 0), ("-Italic", "Italic", 0, 1), ("-BoldItalic", "BoldItalic", 1, 1))
    try:
        for suffix, file, bold, italic in styles:
            pdfmetrics.registerFont(TTFont(f"CO4-{family}{suffix}", str(FONT_DIR / f"{family}-{file}.ttf")))
    except TTFError:
        raise RenderError("The PDF font isn't installed on this server.") from None
    for suffix, _, bold, italic in styles:
        addMapping(f"CO4-{family}", bold, italic, f"CO4-{family}{suffix}")
    _REGISTERED.add(family)


def _check_glyphs(lay: Layout, family: str) -> None:
    from reportlab.pdfbase import pdfmetrics
    covered = set.intersection(*(set(pdfmetrics.getFont(f"CO4-{family}{s}").face.charToGlyph)
                                 for s in ("", "-Bold", "-Italic", "-BoldItalic")))
    missing = sorted({c for t in lay.texts() for c in t if not c.isspace() and ord(c) not in covered})
    if missing:  # refuse rather than print empty boxes or silently drop characters
        shown = " ".join(f"U+{ord(c):04X}" for c in missing[:8])
        raise RenderError(f"The PDF font can't show some characters in this résumé ({shown}). Create a DOCX instead.")


@dataclass(frozen=True)
class Measure:
    """Deterministic layout facts of a rendered PDF (points). `last_page_used` / `remaining`: content height used on
    the last page and the usable space left below it; `overflow`: content continues past the first page."""

    pages: int
    content_width: float
    content_height: float  # the usable area of one page
    last_page_used: float
    remaining: float

    @property
    def overflow(self) -> bool:
        return self.pages > 1


def _pdf(lay: Layout, d: Design) -> tuple[bytes, Measure]:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.platypus import HRFlowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    _fonts(d.font)
    _check_glyphs(lay, d.font)
    f = f"CO4-{d.font}"
    base = ParagraphStyle("base", fontName=f, fontSize=d.base[0], leading=d.base[1])
    name = ParagraphStyle("name", parent=base, fontName=f"{f}-Bold", fontSize=d.name[0], leading=d.name[1])
    contact = ParagraphStyle("contact", parent=base, fontSize=d.contact[0], leading=d.contact[1], spaceBefore=1)
    section = ParagraphStyle("section", parent=base, fontName=f"{f}-Bold", fontSize=d.section[0], leading=d.section[1],
                             spaceBefore=d.section[2], textColor=colors.HexColor(d.section_color))
    skill = ParagraphStyle("skill", parent=base, leftIndent=d.bullet_indent, firstLineIndent=-d.bullet_indent)
    group = ParagraphStyle("group", parent=base, fontName=f"{f}-BoldItalic",
                           fontSize=d.group[0], spaceBefore=d.group[1], textColor=colors.HexColor("#333333"))
    right = ParagraphStyle("right", parent=base, alignment=TA_RIGHT)
    bullet = ParagraphStyle("bullet", parent=base, leftIndent=bullet_indent(d), bulletIndent=1, spaceBefore=d.bullet_space,
                            bulletFontName=f, bulletFontSize=d.base[0])

    left_right, top_bottom = d.margins[0] * inch, d.margins[1] * inch
    width = LETTER[0] - 2 * left_right - 12  # the page frame keeps 6 pt of padding on each side

    def link(url: str, shown: str) -> str:
        return f"<link href={quoteattr(url)} color={quoteattr(d.accent)}>{escape(shown)}</link>"

    def links(e: Entry) -> str:
        return LINK_SEP.join(link(u, s) for s, u in e.links)

    def head(e: Entry) -> list[Any]:
        """The heading line (dates right-aligned), plus a links line below when a project's links don't fit on it."""
        inline = bool(e.links) and links_inline(e, d)
        left = f"<b>{escape(e.heading)}</b>" + (f" — {escape(e.detail)}" if e.detail else "")
        left += f"{SEP}{links(e)}" if inline else ""
        side = stringWidth(e.right, f, d.base[0]) + 6 if e.right else 0
        t = Table([[Paragraph(left, base), Paragraph(escape(e.right or ""), right)]], colWidths=[width - side, side or 0.01])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        return [t] + ([Paragraph(links(e), base)] if e.links and not inline else [])

    def bullets(items: tuple[str, ...]) -> list[Any]:
        return [Paragraph(escape(b), bullet, bulletText="•") for b in items]

    def entry(e: Entry) -> tuple[list[Any], list[Any]]:
        """(what stays together, the rest): a heading never ends a page alone; it stays with its first group heading
        and first bullet."""
        first: list[Any] = [Spacer(1, d.entry_space), *head(e)]
        rest: list[Any] = []
        for n, g in enumerate(e.groups):
            block = ([Paragraph(escape(g.heading), group)] if g.heading else []) + bullets(g.bullets[:1])
            if n == 0:
                first += block
            else:
                rest.append(KeepTogether(block))
            rest += bullets(g.bullets[1:])
        return first, rest

    story: list[Any] = []
    if lay.name:
        story.append(Paragraph(escape(lay.name), name))
    if lay.contact:
        story.append(Paragraph(SEP.join(link(u, s) if u else escape(s) for s, u in contact_line(lay, d)), contact))
    for title, value in _sections(lay):
        header = [Paragraph(escape(title.upper()), section),
                  HRFlowable(width="100%", thickness=d.rule[0], color=colors.HexColor(d.rule[1]), spaceBefore=1,
                             spaceAfter=d.section[3])]
        # A section title stays with its first content (one level of KeepTogether: nesting them breaks pages early).
        if isinstance(value, str):
            story.append(KeepTogether(header + [Paragraph(escape(value), base)]))
        elif title == "Technical Skills":
            lines = [Paragraph(SKILL_SEP.join(f"<b>{escape(c)}:</b> {escape(s)}" for c, s in line), skill)
                     for line in skill_lines(lay, d)]
            story += [KeepTogether(header + lines[:1]), *lines[1:]]
        else:
            for n, (first, rest) in enumerate(entry(e) for e in value):
                story += [KeepTogether(header + first if n == 0 else first), *rest]

    marks: list[tuple[int, float]] = []

    class Doc(SimpleDocTemplate):
        def afterFlowable(self, flowable: Any) -> None:  # noqa: N802 (ReportLab's hook name)
            marks.append((self.page, self.pageTemplate.frames[0]._y))  # the one frame of the page

    out = io.BytesIO()
    doc = Doc(out, pagesize=LETTER, leftMargin=left_right, rightMargin=left_right, topMargin=top_bottom,
              bottomMargin=top_bottom, title="Resume", author="", subject="", creator="", producer="", keywords="",
              invariant=1)  # invariant: fixed creation date and document id
    doc.build(story)
    frame_top = LETTER[1] - top_bottom - 6  # the frame keeps 6 pt of padding
    frame_bottom = top_bottom + 6
    pages, y = marks[-1] if marks else (1, frame_top)
    return out.getvalue(), Measure(pages=pages, content_width=width - 12, content_height=frame_top - frame_bottom,
                                   last_page_used=round(frame_top - y, 1), remaining=round(y - frame_bottom, 1))


# --- DOCX ---


def _docx(lay: Layout, d: Design) -> bytes:
    import docx
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    doc = docx.Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    sec.left_margin = sec.right_margin = Inches(d.margins[0])
    sec.top_margin = sec.bottom_margin = Inches(d.margins[1])
    text_width = Inches(8.5 - 2 * d.margins[0])
    rgb = lambda hex_: RGBColor.from_string(hex_.lstrip("#"))  # noqa: E731

    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = d.docx_font, Pt(d.base[0])
    pf = normal.paragraph_format
    pf.space_after, pf.space_before, pf.line_spacing = Pt(0), Pt(0), Pt(d.base[1])
    heading = doc.styles["Heading 1"]
    heading.font.name, heading.font.size, heading.font.bold = d.docx_font, Pt(d.section[0]), True
    heading.font.color.rgb = rgb(d.section_color)
    heading.paragraph_format.space_before, heading.paragraph_format.space_after = Pt(d.section[2]), Pt(d.section[3])
    heading.paragraph_format.keep_with_next = True
    sub = doc.styles["Heading 2"]  # client/context headings: a real heading style for parsers and screen readers
    sub.font.name, sub.font.size, sub.font.bold, sub.font.italic = d.docx_font, Pt(d.group[0]), True, True
    sub.font.color.rgb = rgb("#333333")
    sub.paragraph_format.space_before, sub.paragraph_format.space_after = Pt(d.group[1]), Pt(0)
    sub.paragraph_format.keep_with_next = True
    border = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for k, v in (("val", "single"), ("sz", str(max(2, round(d.rule[0] * 8)))), ("space", "1"),
                 ("color", d.rule[1].lstrip("#"))):
        bottom.set(qn(f"w:{k}"), v)
    border.append(bottom)
    heading.element.get_or_add_pPr().append(border)
    for style in (normal, heading, sub):  # the same font for every script, no theme fonts
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            fonts.set(qn(attr), d.docx_font)
        for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:cstheme", "w:eastAsiaTheme"):
            fonts.attrib.pop(qn(attr), None)

    def links(paragraph: Any, e: Entry) -> None:
        for i, (shown, url) in enumerate(e.links):
            if i:
                paragraph.add_run(LINK_SEP)
            hyperlink(paragraph, url, shown)

    def hyperlink(paragraph: Any, url: str, shown: str) -> None:
        h = OxmlElement("w:hyperlink")
        h.set(qn("r:id"), paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True))
        run, props, color = OxmlElement("w:r"), OxmlElement("w:rPr"), OxmlElement("w:color")
        color.set(qn("w:val"), d.accent.lstrip("#"))
        props.append(color)
        text = OxmlElement("w:t")
        text.text = shown
        text.set(qn("xml:space"), "preserve")
        run.extend([props, text])
        h.append(run)
        paragraph._p.append(h)

    if lay.name:
        p = doc.add_paragraph()
        p.paragraph_format.line_spacing = Pt(d.name[1])
        run = p.add_run(lay.name)
        run.bold, run.font.size = True, Pt(d.name[0])
    if lay.contact:
        p = doc.add_paragraph()
        for i, (shown, url) in enumerate(contact_line(lay, d)):
            if i:
                p.add_run(SEP).font.size = Pt(d.contact[0])
            if url:
                hyperlink(p, url, shown)
            else:
                p.add_run(shown).font.size = Pt(d.contact[0])
    for title, value in _sections(lay):
        doc.add_paragraph(title.upper(), style="Heading 1")
        if isinstance(value, str):
            doc.add_paragraph(value)
            continue
        if title == "Technical Skills":
            for line in skill_lines(lay, d):
                p = doc.add_paragraph()
                p.paragraph_format.left_indent, p.paragraph_format.first_line_indent = Pt(d.bullet_indent), Pt(-d.bullet_indent)
                for i, (c, s) in enumerate(line):
                    p.add_run(f"{SKILL_SEP if i else ''}{c}:").bold = True
                    p.add_run(f" {s}")
            continue
        for e in value:
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(d.entry_space)
            p.paragraph_format.keep_with_next = bool(e.groups or e.links)
            p.paragraph_format.tab_stops.add_tab_stop(text_width, WD_TAB_ALIGNMENT.RIGHT)
            p.add_run(e.heading).bold = True
            if e.detail:
                p.add_run(f" — {e.detail}")
            inline = bool(e.links) and links_inline(e, d)
            if inline:
                p.add_run(SEP)
                links(p, e)
            if e.right:
                p.add_run(f"\t{e.right}")
            if e.links and not inline:
                p = doc.add_paragraph()
                p.paragraph_format.keep_with_next = bool(e.groups)
                links(p, e)
            for g in e.groups:
                if g.heading:
                    doc.add_paragraph(g.heading, style="Heading 2")
                for b in g.bullets:  # a real hanging indent: wrapped lines align with the text
                    p = doc.add_paragraph()
                    indent = bullet_indent(d)
                    p.paragraph_format.left_indent = Pt(indent)
                    p.paragraph_format.first_line_indent = Pt(-indent + 1)
                    p.paragraph_format.space_before = Pt(d.bullet_space)
                    p.paragraph_format.tab_stops.add_tab_stop(Pt(indent))
                    p.add_run("•\t")
                    p.add_run(b)

    core = doc.core_properties
    core.author = core.comments = core.subject = core.keywords = core.category = core.last_modified_by = ""
    core.title, core.revision = "Resume", 1
    core.created = core.modified = FIXED_TIME.replace(tzinfo=None)
    raw = io.BytesIO()
    doc.save(raw)
    return _repack(raw.getvalue())


def render(fmt: str, resume: dict[str, Any], contact: dict[str, Any]) -> bytes:
    lay = layout(resume, contact)
    if fmt == "pdf":
        return _pdf(lay, DESIGN)[0]
    if fmt == "docx":
        return _docx(lay, DESIGN)
    raise RenderError("Choose PDF or DOCX.")


@dataclass(frozen=True)
class Wrap:
    summary_lines: int
    short_last_lines: tuple[str, ...]  # bullets (as written) whose last rendered line holds at most SHORT_LAST words


SHORT_LAST = 3


def wrap(resume: dict[str, Any], contact: dict[str, Any], d: Design = DESIGN) -> Wrap:
    """How the summary and bullets wrap at the template's text width (the same fonts, sizes and indents as `_pdf`):
    a bullet ending in a line of one to three words spends a whole line on them."""
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph
    lay = layout(resume, contact)
    _fonts(d.font)
    width = (8.5 - 2 * d.margins[0]) * 72 - 12
    base = ParagraphStyle("w", fontName=f"CO4-{d.font}", fontSize=d.base[0], leading=d.base[1])
    bullet = ParagraphStyle("wb", parent=base, leftIndent=bullet_indent(d))

    def lines(text: str, style: Any) -> list[Any]:
        para = Paragraph(escape(text), style)
        para.wrap(width, 100_000)
        return para.blPara.lines

    def last_words(ls: list[Any]) -> int:  # plain text: each line is (extra space, words)
        last = ls[-1]
        return len(last[1]) if isinstance(last, tuple) else len(getattr(last, "words", ()) or ())

    short = tuple(b for e in (*lay.experience, *lay.projects) for g in e.groups for b in g.bullets
                  if len(ls := lines(b, bullet)) > 1 and last_words(ls) <= SHORT_LAST)
    return Wrap(summary_lines=len(lines(lay.summary, base)) if lay.summary else 0, short_last_lines=short)


def measure(resume: dict[str, Any], contact: dict[str, Any]) -> Measure:
    """Pages and space of the PDF these exact rules produce (one deterministic render; nothing stored or changed)."""
    return _pdf(layout(resume, contact), DESIGN)[1]
