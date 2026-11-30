"""Tests for ``happy_bot.document_text``: reading documents as text and cutting them into passages.

Word and OpenDocument files are built here as small zips; the PDF test runs the real ``pdftotext``
and is skipped where Poppler or prlimit is missing.
"""

from __future__ import annotations

import io
import shutil
import sys
import unittest
import unittest.mock
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import document_text  # noqa: E402

WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
ODF = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"


def zipped(part: str, xml: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(part, xml)
    return buffer.getvalue()


class ExtractTests(unittest.TestCase):
    def test_text_markdown_and_binary(self) -> None:
        self.assertEqual(document_text.extract("﻿Fence quote: £400".encode(), ".MD"), "Fence quote: £400")
        self.assertEqual(document_text.extract(b"a\0b", ".txt"), "")
        self.assertEqual(document_text.extract(b"anything", ".exe"), "")

    def test_word_and_opendocument_paragraphs_become_lines(self) -> None:
        docx = zipped("word/document.xml", f'<w:document xmlns:w="{WORD}"><w:body>'
                      '<w:p><w:r><w:t>Fence </w:t></w:r><w:r><w:t>quote</w:t></w:r></w:p>'
                      '<w:p><w:r><w:t>Total 400</w:t></w:r></w:p></w:body></w:document>')
        self.assertEqual(document_text.extract(docx, ".docx"), "Fence quote\nTotal 400")
        odt = zipped("content.xml", f'<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:'
                     f'xmlns:office:1.0" xmlns:text="{ODF}"><office:body><office:text><text:h>Minutes</text:h>'
                     '<text:p>We chose the cedar fence.</text:p></office:text></office:body></office:document-content>')
        self.assertEqual(document_text.extract(odt, ".odt"), "Minutes\nWe chose the cedar fence.")

    def test_broken_or_oversized_office_files_are_skipped(self) -> None:
        self.assertEqual(document_text.extract(b"not a zip", ".docx"), "")
        self.assertEqual(document_text.extract(zipped("other.xml", "<a/>"), ".docx"), "")
        self.assertEqual(document_text.extract(zipped("content.xml", "<unclosed>"), ".odt"), "")
        big = zipped("content.xml", "<a>" + "x" * 100 + "</a>")
        with unittest.mock.patch.object(document_text, "MAX_XML_BYTES", 10):
            self.assertEqual(document_text.extract(big, ".odt"), "")

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("prlimit"), "needs Poppler and prlimit")
    def test_pdf_text_comes_from_pdftotext(self) -> None:
        stream = b"BT /F1 12 Tf 72 720 Td (Fence quote 400) Tj ET"
        objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                   b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
                   b"/Resources << /Font << /F1 5 0 R >> >> >>",
                   b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
                   b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
        pdf, offsets = b"%PDF-1.4\n", []
        for number, body in enumerate(objects, 1):
            offsets.append(len(pdf))
            pdf += b"%d 0 obj\n%s\nendobj\n" % (number, body)
        table = len(pdf)
        pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
        pdf += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
        pdf += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, table)
        self.assertIn("Fence quote 400", document_text.extract(pdf, ".pdf"))
        self.assertEqual(document_text.extract(b"%PDF-broken", ".pdf"), "")
        # A big PDF is read from the open file by pdftotext itself, not loaded here, and is not refused:
        # 30 MB of padding after the document (well past the old 20 MB cap) still gives its text.
        import tempfile
        with tempfile.TemporaryFile() as big:
            big.write(pdf + b"%" + b" " * (30 * 1024 * 1024) + b"\n")
            big.seek(0)
            self.assertIn("Fence quote 400", document_text.extract(big, ".pdf"))

    def test_text_beyond_the_cap_is_cut_not_refused(self) -> None:
        self.assertEqual(document_text.extract(b"abcdefghijklmnop", ".txt", max_chars=10), "abcdefghij")


@unittest.skipUnless(shutil.which("tesseract") and shutil.which("magick") and shutil.which("pdftoppm")
                     and shutil.which("prlimit"), "needs Tesseract, ImageMagick, Poppler and prlimit")
class OcrTests(unittest.TestCase):
    """Text that exists only as a picture: a photo or scan, a scanned PDF page, a picture in a Word file."""

    @classmethod
    def setUpClass(cls) -> None:
        import subprocess
        import tempfile
        cls.folder = tempfile.TemporaryDirectory()
        cls.card = Path(cls.folder.name) / "card.png"
        subprocess.run(["magick", "-size", "900x220", "xc:white", "-font", "DejaVu-Sans", "-pointsize", "44",
                        "-fill", "black", "-annotate", "+20+90", "DRIVER LICENSE",
                        "-annotate", "+20+170", "Example Person 12345", str(cls.card)], check=True)
        cls.scan = Path(cls.folder.name) / "scan.pdf"
        subprocess.run(["magick", str(cls.card), str(cls.scan)], check=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()

    def test_a_picture_is_read(self) -> None:
        self.assertIn("DRIVER LICENSE", document_text.extract(self.card.read_bytes(), ".png"))

    def test_a_scanned_pdf_page_is_read(self) -> None:
        self.assertIn("Example Person", document_text.extract(self.scan.read_bytes(), ".pdf"))

    def test_a_picture_pasted_into_a_word_file_is_read(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", f'<w:document xmlns:w="{WORD}"><w:body><w:p><w:r>'
                             '<w:t>My documents</w:t></w:r></w:p></w:body></w:document>')
            archive.writestr("word/media/image1.png", self.card.read_bytes())
        text = document_text.extract(buffer.getvalue(), ".docx")
        self.assertTrue(text.startswith("My documents"))
        self.assertIn("DRIVER LICENSE", text)

    def test_with_ocr_off_pictures_give_nothing(self) -> None:
        self.assertEqual(document_text.extract(self.card.read_bytes(), ".png", ocr=False), "")
        self.assertEqual(document_text.extract(self.scan.read_bytes(), ".pdf", ocr=False), "")

    def test_a_picture_without_words_gives_nothing(self) -> None:
        self.assertEqual(document_text._useful("a 1 b ~~ ."), "")
        self.assertEqual(document_text._useful("Driver licence number"), "Driver licence number")
        blank = Path(self.folder.name) / "blank.png"
        import subprocess
        subprocess.run(["magick", "-size", "300x300", "xc:skyblue", str(blank)], check=True)
        self.assertEqual(document_text.extract(blank.read_bytes(), ".png"), "")


class PassageTests(unittest.TestCase):
    def test_short_text_is_one_passage_with_its_title(self) -> None:
        self.assertEqual(document_text.passages("fence-quote", "Total   400.\n\n\n\nThanks"),
                         ["fence-quote\nTotal 400.\n\nThanks"])
        self.assertEqual(document_text.passages("empty", "  "), [])

    def test_long_text_overlaps_breaks_at_sentences_and_is_capped(self) -> None:
        sentence = "The cedar fence costs four hundred pounds. "
        pieces = document_text.passages("quote", sentence * 100)
        self.assertGreater(len(pieces), 3)
        for piece in pieces:
            self.assertTrue(piece.startswith("quote\n"))
            self.assertLessEqual(len(piece), len("quote\n") + document_text.PASSAGE_CHARS)
        self.assertTrue(all(piece.endswith(".") for piece in pieces[:-1]))
        tail = pieces[0][-60:]
        self.assertIn(tail[-40:], pieces[1])  # the overlap repeats the end of the previous passage
        with unittest.mock.patch.object(document_text, "MAX_PASSAGES", 2):
            self.assertEqual(len(document_text.passages("quote", sentence * 100)), 2)


if __name__ == "__main__":
    unittest.main()
