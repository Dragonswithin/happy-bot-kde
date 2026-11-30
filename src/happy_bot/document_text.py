"""The readable text of a document file, and that text cut into passages for the meaning index.

``semantic_search`` indexes the documents in the folders the user chose. This module is the part
that turns a document into plain text (``extract``) and the text into overlapping passages
(``passages``), so a search can return the part of a document that answers a question, not only its
name. It opens nothing itself: the caller opens the file safely and hands over the open file (or,
in tests, bytes).

Large files are normal here (manuals, scanned reports), so no file is refused for its size; each
format is read without loading the whole file into this process. Text that exists only as a picture
(a scanned page, a photo of a driver's licence, a picture pasted into a letter) is read with OCR
(Tesseract, ``_ocr``), so it can be found too:

- Plain text and Markdown: the first ``max_chars`` characters, decoded as UTF-8; text with NUL
  bytes is treated as binary.
- PDF: Poppler's ``pdftotext`` reads the file itself, under a memory limit (``PDF_MEMORY_BYTES``),
  a CPU limit (``PDF_CPU_SECONDS``) and a wall-clock limit (``PDF_SECONDS``); reading stops once
  ``max_chars`` of text have arrived. A page with almost no text (``MIN_PAGE_CHARS``: a scan) is
  rendered by ``pdftoppm`` and read with OCR, for up to ``MAX_OCR_PAGES`` pages. Without pdftotext
  or prlimit, PDFs are skipped.
- Pictures (``IMAGE_TYPES``): read with OCR.
- Word (``.docx``) and OpenDocument text (``.odt``): the zip's main XML part, up to
  ``MAX_XML_BYTES`` uncompressed so a crafted archive cannot exhaust memory (``xml.etree`` does not
  expand external entities), then the pictures pasted into it, read with OCR (up to
  ``MAX_OCR_PICTURES`` of at most ``MAX_PICTURE_BYTES`` each).

OCR runs at the lowest CPU priority under its own memory, CPU and time limits, and keeps only text
with a few real words in it (``_useful``), so a holiday photo adds nothing. Without Tesseract,
pictures give no text.

Limits: at most ``max_chars`` of text per document (the user's choice, ``MAX_TEXT_CHARS`` by default:
a few thousand pages; never more than ``TEXT_CHARS_LIMIT``). ``extract`` returns "" for anything it
cannot read.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from typing import BinaryIO
from xml.etree import ElementTree

TEXT_TYPES = {".txt", ".md", ".markdown", ".rst"}
OFFICE_PARTS = {".docx": "word/document.xml", ".odt": "content.xml"}
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp"}
SUPPORTED = TEXT_TYPES | {".pdf"} | set(OFFICE_PARTS) | IMAGE_TYPES
MAX_XML_BYTES = 100 * 1024 * 1024
MAX_TEXT_CHARS = 5_000_000  # the default text read per document
TEXT_CHARS_LIMIT = 50_000_000  # the most a user can choose
PDF_MEMORY_BYTES = 1536 * 1024 * 1024
PDF_CPU_SECONDS = 300
PDF_SECONDS = 600
# OCR: a page with fewer characters than this is treated as a scan; limits per picture or page.
MIN_PAGE_CHARS = 20
MAX_OCR_PAGES = 200
MAX_OCR_PICTURES = 30
MAX_PICTURE_BYTES = 50 * 1024 * 1024
OCR_DPI = 200
OCR_LANGUAGE = "eng"
OCR_MEMORY_BYTES = 1024 * 1024 * 1024
OCR_CPU_SECONDS = 120
OCR_SECONDS = 180
# Passage size in characters, and how much each one repeats of the one before, so a sentence that
# falls on a boundary is still whole in one of them.
PASSAGE_CHARS = 1000
OVERLAP_CHARS = 150
MAX_PASSAGES = TEXT_CHARS_LIMIT // (PASSAGE_CHARS - OVERLAP_CHARS) + 1

# Word paragraphs (w:p) and OpenDocument paragraphs and headings (text:p, text:h) end a line.
_BREAKS = {"{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p",
           "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}p",
           "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}h"}


def _limited(command: list[str], memory: int, cpu: int) -> list[str] | None:
    """``command`` under prlimit's memory and CPU limits, at the lowest priority; None without the tools."""
    limiter = shutil.which("prlimit", path=os.defpath)
    if not limiter or not shutil.which(command[0]):
        return None
    nice = shutil.which("nice", path=os.defpath)
    return [limiter, f"--as={memory}", f"--cpu={cpu}", "--", *([nice, "-n", "19"] if nice else []), *command]


def _read_output(command: list[str], stdin, seconds: int, max_chars: int = MAX_TEXT_CHARS) -> bytes:
    """Run ``command`` reading ``stdin`` (a file or pipe); its output, up to ``max_chars`` of UTF-8."""
    with subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        timer = threading.Timer(seconds, proc.kill)
        timer.start()
        try:
            # UTF-8 uses up to four bytes a character; stop reading once there is enough.
            return proc.stdout.read(max_chars * 4)
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


def _useful(text: str) -> str:
    """OCR text with at least three real words, else "" (a photo of a beach reads as stray letters)."""
    return text.strip() if len(re.findall(r"[^\W\d_]{3,}", text)) >= 3 else ""


def _ocr(source) -> str:
    """The text Tesseract reads in a picture given as an open file or pipe; "" when none or no Tesseract."""
    command = _limited(["tesseract", "stdin", "stdout", "-l", OCR_LANGUAGE], OCR_MEMORY_BYTES, OCR_CPU_SECONDS)
    if command is None:
        return ""
    return _useful(_read_output(command, source, OCR_SECONDS).decode("utf-8", errors="replace"))


def _ocr_bytes(data: bytes) -> str:
    with tempfile.TemporaryFile() as picture:
        picture.write(data)
        picture.seek(0)
        return _ocr(picture)


def _ocr_pdf_page(source: BinaryIO, page: int) -> str:
    """Render one PDF page (1-based) to a picture and read it with OCR."""
    render = _limited(["pdftoppm", "-r", str(OCR_DPI), "-gray", "-png", "-f", str(page), "-l", str(page), "-"],
                      OCR_MEMORY_BYTES, OCR_CPU_SECONDS)
    if render is None:
        return ""
    source.seek(0)
    with subprocess.Popen(render, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        timer = threading.Timer(OCR_SECONDS, proc.kill)
        timer.start()
        try:
            return _ocr(proc.stdout)
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


def _office_text(source: BinaryIO, part: str, ocr: bool = True) -> str:
    try:
        with zipfile.ZipFile(source) as archive:
            info = archive.getinfo(part)
            if info.file_size > MAX_XML_BYTES:
                return ""
            root = ElementTree.fromstring(archive.read(info))
            lines: list[str] = []
            for element in root.iter():
                if element.tag in _BREAKS:
                    line = "".join(element.itertext()).strip()
                    if line:
                        lines.append(line)
            # Pictures pasted into the document: word/media/ in Word, Pictures/ in OpenDocument.
            pictures = [item for item in archive.infolist()
                        if item.filename.startswith(("word/media/", "Pictures/"))
                        and os.path.splitext(item.filename)[1].lower() in IMAGE_TYPES
                        and item.file_size <= MAX_PICTURE_BYTES][:MAX_OCR_PICTURES if ocr else 0]
            for item in pictures:
                found = _ocr_bytes(archive.read(item))
                if found:
                    lines.append(found)
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, OSError, RuntimeError, ValueError):
        return ""
    return "\n".join(lines)


def _pdf_text(source: BinaryIO, ocr: bool = True, max_chars: int = MAX_TEXT_CHARS) -> str:
    command = _limited(["pdftotext", "-enc", "UTF-8", "-", "-"], PDF_MEMORY_BYTES, PDF_CPU_SECONDS)
    if command is None:
        return ""
    text = _read_output(command, source, PDF_SECONDS, max_chars).decode("utf-8", errors="replace")
    # pdftotext ends every page with a form feed; a page with (almost) no text is a scan: read it with OCR.
    pages = text.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    scanned = 0
    for index, page in enumerate(pages):
        if ocr and len(page.strip()) < MIN_PAGE_CHARS and scanned < MAX_OCR_PAGES:
            scanned += 1
            pages[index] = _ocr_pdf_page(source, index + 1) or page
    return "\n\n".join(page.strip() for page in pages if page.strip())


def extract(source: BinaryIO | bytes, suffix: str, name: str = "document", ocr: bool = True,
            max_chars: int = MAX_TEXT_CHARS) -> str:
    """The plain text of an open document file (or its bytes), ``suffix`` like ".pdf"; "" when unreadable.

    Without ``ocr`` nothing is read from pictures: a picture gives "", a PDF only its text layer and a
    Word or OpenDocument file only its text. At most ``max_chars`` of text are kept.
    """
    suffix = suffix.lower()
    if isinstance(source, bytes):
        if suffix not in {".pdf"} | IMAGE_TYPES:
            source = io.BytesIO(source)
        else:  # pdftotext and tesseract need a real file to read from
            with tempfile.TemporaryFile() as copy:
                copy.write(source)
                copy.seek(0)
                return extract(copy, suffix, name, ocr, max_chars)
    source.seek(0)
    if suffix in TEXT_TYPES:
        data = source.read(max_chars * 4)
        if b"\0" in data:
            return ""
        text = data.decode("utf-8-sig", errors="replace")
    elif suffix == ".pdf":
        text = _pdf_text(source, ocr, max_chars)
    elif suffix in OFFICE_PARTS:
        text = _office_text(source, OFFICE_PARTS[suffix], ocr)
    elif suffix in IMAGE_TYPES and ocr:
        text = _ocr(source)
    else:
        return ""
    return text.strip()[:max_chars]


def passages(title: str, text: str) -> list[str]:
    """``text`` in overlapping pieces of about ``PASSAGE_CHARS``, each starting with ``title``.

    Pieces end at a paragraph or sentence break when there is one in their second half, so they
    read as whole thoughts. The title (the file's name) helps a search for "the fence quote" find
    a passage of ``fence-quote.pdf`` that never says "fence".
    """
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    pieces: list[str] = []
    start = 0
    while start < len(text) and len(pieces) < MAX_PASSAGES:
        end = min(len(text), start + PASSAGE_CHARS)
        if end < len(text):
            window = text[start + PASSAGE_CHARS // 2:end]
            cut = max(window.rfind("\n\n"), window.rfind(". "), window.rfind("\n"))
            if cut >= 0:
                end = start + PASSAGE_CHARS // 2 + cut + 1
        piece = text[start:end].strip()
        if piece:
            pieces.append(f"{title}\n{piece}")
        if end >= len(text):
            break
        start = max(end - OVERLAP_CHARS, start + 1)
    return pieces
