"""Resume file validation and local text extraction: PDF through pypdf, DOCX through the standard library (zip + XML).

The upload is untrusted. Nothing in it is executed, fetched (links are only read as text) or written to disk, and the
type is decided by content, never by filename or browser MIME type. `extract_isolated` runs the parsers in a short-lived
child process with time and memory limits. Error messages never contain document contents."""

import io
import multiprocessing
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Literal

MAX_PDF_PAGES = 10
MAX_TEXT_CHARS = 60_000
MIN_TEXT_CHARS = 40  # less than this from a whole PDF means it is (almost) all images
DOCX_MAX_MEMBERS = 1000
DOCX_MAX_TOTAL = 100 * 1024 * 1024  # declared uncompressed size of the whole archive
DOCX_MAX_PART = 10 * 1024 * 1024  # bytes actually decompressed per XML part read
DOCX_MAX_RATIO = 200  # compression ratio beyond this (for parts over 1 MB) is treated as a zip bomb
TIMEOUT_SECONDS = 20
MEMORY_LIMIT = 1024 * 1024 * 1024

DOCX_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
TEXT_ONLY_HINT = "Upload a text-based PDF (one where you can select the text) or a DOCX file."


class ResumeFileError(ValueError):
    """A user-facing reason the file can't be read. Never includes document contents."""


@dataclass
class Line:
    text: str
    heading: bool = False  # DOCX heading/title style
    bullet: bool = False  # DOCX list paragraph (PDF bullets are detected from the text)


@dataclass
class ExtractedText:
    kind: Literal["pdf", "docx"]
    lines: list[Line]
    links: list[str] = field(default_factory=list)  # hyperlink targets found in the file (never fetched)
    pages: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏ -‮⁠-⁯﻿]")


def _clean(text: str) -> str:
    # NFKC folds ligatures (ﬁ → fi) and full-width forms; control and bidi-override characters are dropped.
    text = _CONTROL.sub("", unicodedata.normalize("NFKC", text.replace("\t", "   ")))
    return re.sub(r"[  ]{4,}", "   ", text).strip()


def detect(data: bytes) -> Literal["pdf", "docx"]:
    if data.startswith(b"%PDF-") or data[:1024].lstrip().startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        return "docx"
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        raise ResumeFileError("This looks like a legacy .doc file or a password-protected Word document, which can't "
                              "be read. Save it as .docx (without a password) or PDF and try again.")
    raise ResumeFileError("Unsupported file. Upload a PDF or DOCX resume.")


def extract(data: bytes) -> ExtractedText:
    """Validates and extracts in the current process (tests call this directly)."""
    if not data:
        raise ResumeFileError("The file is empty.")
    doc = _pdf(data) if detect(data) == "pdf" else _docx(data)
    doc.lines = [line for line in doc.lines if line.text]
    total = 0
    for i, line in enumerate(doc.lines):
        total += len(line.text) + 1
        if total > MAX_TEXT_CHARS:
            doc.lines = doc.lines[:i]
            doc.warnings.append("The document is unusually long for a resume; only the first part was read.")
            break
    return doc


# --- PDF ---

def _pdf(data: bytes) -> ExtractedText:
    from pypdf import PdfReader  # imported here so the API process only loads it in the extraction child

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:  # owner-password-only PDFs open with an empty user password; anything else is refused
                opened = bool(reader.decrypt(""))
            except Exception:
                opened = False
            if not opened:
                raise ResumeFileError("This PDF is password-protected or encrypted, so it can't be read. Save an "
                                      "unprotected copy, or upload a DOCX.")
        count = len(reader.pages)
    except ResumeFileError:
        raise
    except Exception:
        raise ResumeFileError("This PDF appears to be damaged or isn't a valid PDF.") from None
    if count == 0:
        raise ResumeFileError("This PDF has no pages.")
    if count > MAX_PDF_PAGES:
        raise ResumeFileError(f"This PDF has {count} pages; resumes of up to {MAX_PDF_PAGES} pages are supported.")

    lines: list[Line] = []
    links: list[str] = []
    empty_pages = 0
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception:
            raise ResumeFileError("This PDF appears to be damaged or isn't a valid PDF.") from None
        page_lines = [Line(_clean(t)) for t in text.splitlines()]
        empty_pages += not any(line.text for line in page_lines)
        lines += page_lines
        try:
            for annot in page.get("/Annots") or []:
                action = annot.get_object().get("/A") or {}
                if action.get("/S") == "/URI" and isinstance(action.get("/URI"), str):
                    links.append(_clean(action["/URI"])[:2048])
        except Exception:
            pass  # links are a bonus; the visible text still has them in most resumes
    if sum(len(line.text) for line in lines) < MIN_TEXT_CHARS:
        raise ResumeFileError("No selectable text was found in this PDF; it may be a scanned image. Text recognition "
                              "(OCR) isn't available. " + TEXT_ONLY_HINT)
    doc = ExtractedText("pdf", lines, links, pages=count)
    if empty_pages:
        doc.warnings.append(f"{empty_pages} page(s) had no selectable text (images or scans aren't read).")
    return doc


# --- DOCX ---

WNS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _read_part(z: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        with z.open(name) as f:
            data = f.read(DOCX_MAX_PART + 1)  # bounded: the declared size in the archive may lie
    except KeyError:
        return None
    if len(data) > DOCX_MAX_PART:
        raise ResumeFileError("This DOCX file contains a part that is too large to read safely.")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:  # never in genuine DOCX parts; blocks entity-expansion tricks
        raise ResumeFileError("This DOCX file contains unsupported XML and can't be read safely.")
    return data


def _check_archive(z: zipfile.ZipFile) -> None:
    infos = z.infolist()
    if len(infos) > DOCX_MAX_MEMBERS:
        raise ResumeFileError("This DOCX file has too many parts to read safely.")
    total = 0
    for i in infos:
        path = PurePosixPath(i.filename)
        if i.filename.startswith(("/", "\\")) or "\\" in i.filename or ".." in path.parts or ":" in i.filename:
            raise ResumeFileError("This DOCX file contains unsafe file paths and can't be read.")
        if i.flag_bits & 0x1:
            raise ResumeFileError("This DOCX file is encrypted. Save an unprotected copy and try again.")
        total += i.file_size
        if i.file_size > 1024 * 1024 and i.file_size > DOCX_MAX_RATIO * max(i.compress_size, 1):
            raise ResumeFileError("This DOCX file is compressed in an unsafe way (possible zip bomb) and can't be read.")
    if total > DOCX_MAX_TOTAL:
        raise ResumeFileError("This DOCX file expands to more data than a resume should; it can't be read safely.")


def _paragraph(p: ET.Element, out: list[Line]) -> None:
    style = p.find(f"{WNS}pPr/{WNS}pStyle")
    style_id = (style.get(f"{WNS}val") or "") if style is not None else ""
    heading = style_id.lower().startswith(("heading", "title"))
    bullet = p.find(f"{WNS}pPr/{WNS}numPr") is not None or "list" in style_id.lower()
    parts: list[str] = []
    nested: list[ET.Element] = []

    def walk(el: ET.Element) -> None:
        for child in el:
            tag = child.tag
            if tag == f"{WNS}txbxContent":
                nested.append(child)  # text boxes are emitted after the paragraph that anchors them
            elif tag == MC_FALLBACK:
                continue  # duplicate of the preferred (mc:Choice) content
            elif tag == f"{WNS}t":
                parts.append(child.text or "")
            elif tag == f"{WNS}tab":
                parts.append("\t")
            elif tag in (f"{WNS}br", f"{WNS}cr"):
                parts.append("\n")
            elif tag == f"{WNS}noBreakHyphen":
                parts.append("-")
            elif tag not in (f"{WNS}delText", f"{WNS}instrText"):  # deleted revisions and field codes are not text
                walk(child)

    walk(p)
    for text in "".join(parts).split("\n"):
        out.append(Line(_clean(text), heading=heading, bullet=bullet))
    for box in nested:
        _block(box, out)


def _block(el: ET.Element, out: list[Line]) -> None:
    for child in el:
        if child.tag == f"{WNS}p":
            _paragraph(child, out)
        elif child.tag == f"{WNS}tbl":
            for row in child.iter(f"{WNS}tr"):
                cells = row.findall(f"{WNS}tc")
                texts = []
                for cell in cells:
                    cell_lines: list[Line] = []
                    _block(cell, cell_lines)
                    texts.append([line for line in cell_lines if line.text])
                if all(len(t) <= 1 for t in texts):  # a simple row ("Title | Dates") stays on one line
                    joined = " | ".join(t[0].text for t in texts if t)
                    out.append(Line(joined, heading=any(t and t[0].heading for t in texts),
                                    bullet=len(texts) == 1 and bool(texts[0]) and texts[0][0].bullet))
                else:  # layout tables (e.g. two columns): each cell's content in order
                    out.extend(line for t in texts for line in t)
        elif child.tag in (f"{WNS}sdt", f"{WNS}sdtContent", f"{WNS}customXml", f"{WNS}body"):
            _block(child, out)


def _docx(data: bytes) -> ExtractedText:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ResumeFileError("This file isn't a valid DOCX document.") from None
    with z:
        _check_archive(z)
        types = _read_part(z, "[Content_Types].xml") or b""
        if b"macroEnabled" in types or b"template.main+xml" in types:
            raise ResumeFileError("Macro-enabled documents and templates aren't supported. Save the resume as a "
                                  "regular .docx file.")
        if DOCX_MAIN.encode() not in types:
            raise ResumeFileError("This file isn't a Word (DOCX) document. Upload a PDF or DOCX resume.")
        names = z.namelist()
        try:
            lines: list[Line] = []
            for name in sorted(n for n in names if re.fullmatch(r"word/header\d*\.xml", n)):
                part = _read_part(z, name)
                if part:
                    _block(ET.fromstring(part), lines)
            seen: set[str] = set()  # first-page and default headers often repeat the same text
            lines = [line for line in lines if not (line.text in seen or seen.add(line.text))]
            document = _read_part(z, "word/document.xml")
            if document is None:
                raise ResumeFileError("This file isn't a valid DOCX document.")
            body = ET.fromstring(document).find(f"{WNS}body")
            if body is not None:
                _block(body, lines)
            links = []
            rels = _read_part(z, "word/_rels/document.xml.rels")
            if rels:
                for rel in ET.fromstring(rels):
                    if rel.get("Type", "").endswith("/hyperlink") and rel.get("TargetMode") == "External":
                        links.append(_clean(rel.get("Target", ""))[:2048])
        except ET.ParseError:
            raise ResumeFileError("This DOCX file is damaged and can't be read.") from None
    if sum(len(line.text) for line in lines) < MIN_TEXT_CHARS:
        raise ResumeFileError("No text was found in this DOCX file. " + TEXT_ONLY_HINT)
    return ExtractedText("docx", lines, links)


# --- Process isolation ---

def _child(conn: "multiprocessing.connection.Connection", data: bytes) -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    resource.setrlimit(resource.RLIMIT_CPU, (TIMEOUT_SECONDS + 1, TIMEOUT_SECONDS + 1))
    try:
        conn.send(("ok", extract(data)))
    except ResumeFileError as exc:
        conn.send(("error", str(exc)))
    except MemoryError:
        conn.send(("error", "This file needs too much memory to read safely."))
    except Exception:
        conn.send(("error", "The file couldn't be read. It may be damaged."))
    finally:
        conn.close()


def extract_isolated(data: bytes, timeout: float = TIMEOUT_SECONDS) -> ExtractedText:
    """`extract` in a fresh child process (spawn: no inherited threads or DB connections) that is killed on timeout."""
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(child, data), daemon=True)
    proc.start()
    child.close()
    try:
        if not parent.poll(timeout):
            raise ResumeFileError("Reading this file took too long. Try a simpler PDF or a DOCX file.")
        try:
            status, value = parent.recv()
        except EOFError:
            raise ResumeFileError("The file couldn't be read safely (the reader stopped unexpectedly).") from None
    finally:
        parent.close()
        if proc.is_alive():
            proc.kill()
        proc.join(5)
    if status != "ok":
        raise ResumeFileError(value)
    return value
