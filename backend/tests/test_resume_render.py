"""Stage 2D.4C: deterministic résumé rendering (PDF and DOCX) from a frozen approval's `resume` and `contact`.
Fictional data only. The output is checked with independent parsers (pypdf, python-docx, zipfile), not the renderer."""

import io
import re
import zipfile

import docx
import pytest
from pypdf import PdfReader

from app.services.resume_render import RENDERER_VERSION, RenderError, layout, render

RESUME = {
    "prompt_version": "resume-draft-v4",
    "summary": [{"text": "Backend engineer who builds Python APIs.", "facts": ["X1.1"], "edited": False},
                {"text": "Mentors junior engineers.", "facts": ["X1.4"], "edited": True}],
    "experience": [
        {"ref": "X1", "record_id": "r1", "name": "Lumen Ledger Inc.", "title": "Senior Backend Engineer",
         "dates": "Mar 2021 – Present", "location": None, "bullets": [
             {"text": "Designed and built a REST API in FastAPI handling 2,500 requests per second at peak", "facts": ["X1.1"], "edited": False},
             {"text": "Cut p95 query latency from 800 ms to 120 ms", "facts": ["X1.2"], "edited": False}]},
        {"ref": "X2", "record_id": "r2", "name": "Brightfield Analytics", "title": "Software Engineer",
         "dates": "Jun 2018 – Feb 2021", "location": "Portland, OR",
         "bullets": [{"text": "Reduced nightly ETL runtime by 35% by batching MySQL writes", "facts": ["X2.2"], "edited": False}]}],
    "projects": [{"ref": "P1", "record_id": "r3", "name": "Open Rate Limiter", "title": "Open-source maintainer", "dates": "",
                  "location": None, "bullets": [{"text": "Token-bucket rate limiter with 300 GitHub stars", "facts": ["P1.1"], "edited": False}]}],
    "skills": ["Python", "FastAPI", "C++", "C#"],
    "education": [{"ref": "E1", "record_id": "r4", "institution": "Fictional State University", "degree": "B.S.",
                   "field_of_study": "Computer Science", "dates": "2018"}],
    "omitted": ["X9-OMITTED-REF"],
    "gaps": [{"requirement": "Payments domain experience", "note": "GAP-NOTE-NEVER-RENDERED"}],
}
CONTACT = {"first_name": "Morgan", "middle_name": "Q", "last_name": "Testwell", "preferred_name": None,
           "email": "morgan.testwell@example.com", "phone": "+1 555 010 4477", "city": "Fictionville", "region": "OR",
           "country": None, "links": [{"kind": "github", "label": None, "url": "https://github.com/morgan-testwell-demo"}]}
BULLETS = [b["text"] for s in (*RESUME["experience"], *RESUME["projects"]) for b in s["bullets"]]


def pdf_text(data: bytes) -> str:
    """The extracted text, whitespace collapsed and list bullets ("•") removed."""
    return " ".join(" ".join(p.extract_text().replace("•", " ").split()) for p in PdfReader(io.BytesIO(data)).pages)


def docx_paragraphs(data: bytes) -> list[tuple[str, str]]:
    return [(p.style.name, p.text) for p in docx.Document(io.BytesIO(data)).paragraphs]


def test_the_same_approval_renders_to_the_same_bytes() -> None:
    assert RENDERER_VERSION == "resume-render-v1"
    for fmt in ("pdf", "docx"):
        assert render(fmt, RESUME, CONTACT) == render(fmt, RESUME, CONTACT), fmt


def test_pdf_holds_every_approved_line_in_order_and_nothing_internal() -> None:
    data = render("pdf", RESUME, CONTACT)
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) == 1 and not reader.is_encrypted
    text = pdf_text(data)
    order = ["Morgan Testwell", "SUMMARY", "Backend engineer who builds Python APIs. Mentors junior engineers.", "SKILLS",
             "Python, FastAPI, C++, C#", "EXPERIENCE", "Lumen Ledger Inc., Senior Backend Engineer", "Mar 2021 – Present",
             *BULLETS[:2], "Brightfield Analytics, Software Engineer, Portland, OR", BULLETS[2], "PROJECTS",
             "Open Rate Limiter, Open-source maintainer", BULLETS[3], "EDUCATION",
             "Fictional State University, B.S., Computer Science 2018"]
    positions = [text.find(t) for t in order]
    assert -1 not in positions and positions == sorted(positions), dict(zip(order, positions))
    for internal in ("X1.1", "X9-OMITTED-REF", "GAP-NOTE", "Payments domain", "resume-draft", "r1", "edited"):
        assert internal not in text, internal
    assert "Morgan Q" not in text  # the header shows the preferred/first and last name
    meta = reader.metadata
    assert meta.title == "Resume" and not meta.author and not meta.creator and "ReportLab" not in str(meta.producer or "")
    links = [a["/A"]["/URI"] for page in reader.pages for a in (o.get_object() for o in page.get("/Annots", []))]
    assert links == ["https://github.com/morgan-testwell-demo"]


def test_docx_is_a_clean_editable_document_with_the_same_content() -> None:
    data = render("docx", RESUME, CONTACT)
    paragraphs = docx_paragraphs(data)
    assert ("Heading 1", "EXPERIENCE") in paragraphs
    assert [t for s, t in paragraphs if s == "List Bullet"] == BULLETS
    assert ("Normal", "Lumen Ledger Inc., Senior Backend Engineer\tMar 2021 – Present") in paragraphs
    archive = zipfile.ZipFile(io.BytesIO(data))
    names = archive.namelist()
    assert not [n for n in names if re.search(r"comments|thumbnail|customXml|app\.xml|people|vbaProject", n)]
    blob = b"".join(archive.read(n) for n in names)
    for marker in (b"python-docx", b"<w:ins ", b"<w:del ", b"X1.1", b"GAP-NOTE", b"X9-OMITTED"):
        assert marker not in blob, marker
    assert {i.date_time for i in archive.infolist()} == {(1980, 1, 1, 0, 0, 0)}
    core = docx.Document(io.BytesIO(data)).core_properties
    assert (core.title, core.author, core.comments, core.created.year) == ("Resume", "", "", 2000)
    assert b'Target="https://github.com/morgan-testwell-demo" TargetMode="External"' in archive.read("word/_rels/document.xml.rels")


def test_missing_optional_fields_leave_no_empty_artifacts() -> None:
    sparse = {"summary": [], "experience": [{"name": "Kestrel Freight Co.", "title": None, "dates": "", "location": None,
                                             "bullets": [{"text": "Built and tested the driver check-in API"}]}],
              "projects": [], "skills": [], "education": [], "omitted": [], "gaps": []}
    lay = layout(sparse, {"first_name": "Riley", "links": []})
    assert (lay.name, lay.contact, lay.links, lay.summary, lay.skills, lay.projects) == ("Riley", (), (), None, None, ())
    text = pdf_text(render("pdf", sparse, {"first_name": "Riley"}))
    assert text == "Riley EXPERIENCE Kestrel Freight Co. Built and tested the driver check-in API"
    assert [t for _, t in docx_paragraphs(render("docx", sparse, {}))] == [
        "EXPERIENCE", "Kestrel Freight Co.", "Built and tested the driver check-in API"]


def test_long_resumes_get_more_pages_and_keep_every_bullet() -> None:
    long_name = "Very Long Fictional Organization Name — Platform Infrastructure & Reliability Group (Europe, Middle East)"
    experience = [{"name": f"{long_name} {i}", "title": "Staff Engineer", "dates": f"Jan 20{10 + i} – Dec 20{11 + i}",
                   "location": "Zürich", "bullets": [{"text": f"Bullet {i}.{j} “quoted” — €12k → €9k, ≤ 50 ms… naïve café"}
                                                     for j in range(1, 7)]} for i in range(1, 7)]
    resume = {**RESUME, "experience": experience}
    data = render("pdf", resume, CONTACT)
    assert len(PdfReader(io.BytesIO(data)).pages) >= 2
    text = pdf_text(data)
    expected = [b["text"] for e in experience for b in e["bullets"]]
    positions = [text.find(t) for t in expected]
    assert -1 not in positions and positions == sorted(positions)  # nothing dropped or reordered, Unicode intact
    assert [t for s, t in docx_paragraphs(render("docx", resume, CONTACT)) if s == "List Bullet"][:len(expected)] == expected


def test_markup_in_content_is_text_not_formatting() -> None:
    tricky = {**RESUME, "summary": [{"text": "Built <b>APIs</b> & tools for R&D <link href='x'>"}]}
    assert "Built <b>APIs</b> & tools for R&D <link href='x'>" in pdf_text(render("pdf", tricky, CONTACT))
    assert ("Normal", "Built <b>APIs</b> & tools for R&D <link href='x'>") in docx_paragraphs(render("docx", tricky, CONTACT))


def test_characters_the_pdf_font_lacks_are_refused_not_dropped() -> None:
    cjk = {**RESUME, "skills": ["Python", "中文"]}
    with pytest.raises(RenderError, match=r"can't show some characters .*U\+4E2D.*Create a DOCX instead"):
        render("pdf", cjk, CONTACT)
    assert "Python, 中文" in [t for _, t in docx_paragraphs(render("docx", cjk, CONTACT))]  # DOCX keeps every character
    with pytest.raises(RenderError):
        render("html", RESUME, CONTACT)


def test_only_http_links_are_linked() -> None:
    contact = {**CONTACT, "links": [{"url": "javascript:alert(1)"}, {"url": "https://example.com/a"}]}
    assert layout(RESUME, contact).links == (("example.com/a", "https://example.com/a"),)
