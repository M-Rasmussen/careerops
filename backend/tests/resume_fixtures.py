"""Builds small synthetic resumes (PDF and DOCX) in memory for tests. All people, companies and links are fictional."""

import io
import zipfile
from xml.sax.saxutils import escape

FICTIONAL_RESUME = [
    "Jordan Q. Sample",
    "Springfield, OR | jordan.sample@example.com | (555) 010-0199",
    "linkedin.com/in/jordan-sample-demo | github.com/jordan-sample-demo",
    "SUMMARY",
    "Backend engineer who likes boring, reliable systems.",
    "EXPERIENCE",
    "Software Engineer                    Mar 2021 – Present",
    "Fictional Analytics Co., Portland, OR",
    "• Moved nightly batch jobs to a task queue, cutting runtime by 40%",
    "• Added integration tests for billing exports",
    "Technologies: Python, FastAPI, PostgreSQL",
    "Sample Web Studio — Springfield, OR",
    "Junior Developer | Jul 2018 - Feb 2021",
    "• Built and maintained 25+ client websites with JavaScript and React",
    "EDUCATION",
    "Example State University, Springfield, OR",
    "Bachelor of Science in Computer Science, May 2018",
    "GPA: 3.7",
    "SKILLS",
    "Languages: Python, JavaScript, Java, SQL",
    "Tools: Docker, Git, Azure, Quuxworks",
]


def make_pdf(pages: list[list[str]], links: tuple[str, ...] = ()) -> bytes:
    """A minimal valid PDF: one text line per string (Helvetica, WinAnsi), optional link annotations on page 1."""
    objects: list[bytes] = []

    def add(body: str | bytes) -> int:
        objects.append(body.encode("latin-1") if isinstance(body, str) else body)
        return len(objects)

    catalog = add("")  # filled in below
    page_tree = add("")
    font = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    page_ids = []
    for n, lines in enumerate(pages):
        ops = "BT /F1 10 Tf 14 TL 50 780 Td " + " ".join(f"<{line.encode('cp1252').hex()}> Tj T*" for line in lines) + " ET"
        if not lines:
            ops = "0 0 m 200 200 l S"  # a drawing, no text (like a scanned page)
        stream = ops.encode("latin-1")
        content = add(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        annots = ""
        if n == 0 and links:
            ids = [add(f"<< /Type /Annot /Subtype /Link /Rect [50 50 150 60] /A << /S /URI /URI ({u}) >> >>") for u in links]
            annots = " /Annots [" + " ".join(f"{i} 0 R" for i in ids) + "]"
        page_ids.append(add(f"<< /Type /Page /Parent {page_tree} 0 R /MediaBox [0 0 612 792] /Contents {content} 0 R"
                            f" /Resources << /Font << /F1 {font} 0 R >> >>{annots} >>"))
    objects[catalog - 1] = f"<< /Type /Catalog /Pages {page_tree} 0 R >>".encode()
    objects[page_tree - 1] = f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_ids)}] /Count {len(page_ids)} >>".encode()

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (i, body))
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, catalog, xref))
    return out.getvalue()


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" ' \
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
CONTENT_TYPES = ('<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                 '<Override PartName="/word/document.xml" ContentType="{ct}"/></Types>')
DOCX_CT = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


def para(text: str, style: str | None = None, bullet: bool = False) -> str:
    ppr = ""
    if style or bullet:
        ppr = "<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "") + \
              ('<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>' if bullet else "") + "</w:pPr>"
    runs = "<w:r><w:tab/></w:r>".join(f"<w:r><w:t xml:space=\"preserve\">{escape(t)}</w:t></w:r>" for t in text.split("\t"))
    return f"<w:p>{ppr}{runs}</w:p>"


def table(rows: list[list[str]]) -> str:
    return "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{para(c)}</w:tc>" for c in r) + "</w:tr>" for r in rows) + "</w:tbl>"


def make_docx(body: str, *, header: str = "", hyperlinks: tuple[str, ...] = (), content_type: str = DOCX_CT,
              extra: dict[str, bytes] | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES.format(ct=content_type))
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {W}><w:body>{body}</w:body></w:document>')
        if header:
            z.writestr("word/header1.xml", f'<?xml version="1.0"?><w:hdr {W}>{header}</w:hdr>')
        rels = "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                       f'relationships/hyperlink" Target="{escape(u)}" TargetMode="External"/>' for i, u in enumerate(hyperlinks))
        z.writestr("word/_rels/document.xml.rels",
                   f'<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>')
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return out.getvalue()


def resume_docx() -> bytes:
    heads = {"SUMMARY", "EXPERIENCE", "EDUCATION", "SKILLS"}
    body = []
    for line in FICTIONAL_RESUME:
        if line in heads:
            body.append(para(line.title(), style="Heading1"))
        elif line.startswith("• "):
            body.append(para(line[2:], bullet=True))
        elif line.startswith("Software Engineer"):
            body.append(table([["Software Engineer", "Mar 2021 – Present"]]))  # dates right-aligned in a table
        else:
            body.append(para(line))
    return make_docx("".join(body), hyperlinks=("https://www.linkedin.com/in/jordan-sample-demo/",))
