from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from pypdf import PageObject

from processor.documents import DocumentInfo, inspect_document
from processor.native import extract_native
from processor.tests.fixtures.samples import write_pdf


FIXTURES = Path(__file__).with_name("fixtures")


class DocumentTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "sample"

    def test_count_only_at_decision_boundary(self):
        with patch.object(PageObject, "get_contents") as contents, \
                patch.object(PageObject, "extract_text") as extract, \
                patch("subprocess.Popen") as external:
            for count in (9, 10, 11):
                with self.subTest(count=count):
                    write_pdf(self.path, ["Fictional page"] * count)
                    self.assertEqual(inspect_document(self.path), DocumentInfo("pdf", count, "ready"))
            contents.assert_not_called()
            extract.assert_not_called()
            external.assert_not_called()

    def test_selection_on_misleading_extension(self):
        path = self.path.with_suffix(".jpeg")
        write_pdf(path, ["Skip", "Bruma", None, "Junco"] + [None] * 6)
        with patch.object(PageObject, "extract_text", autospec=True,
                          side_effect=PageObject.extract_text) as extract:
            result = extract_native(path, pages=[4, 2, 4])
            self.assertEqual(extract.call_count, 2)
        self.assertEqual(result.document, DocumentInfo("pdf", 10, "ready"))
        self.assertEqual([(p.number, p.text) for p in result.pages], [(2, "Bruma"), (4, "Junco")])
        self.assertNotIn("Bruma", repr(result))
        self.assertEqual((result.characters, result.utf8_bytes, result.estimated_tokens), (10, 10, 3))

    def test_no_partial_work_for_invalid_selection(self):
        write_pdf(self.path, ["one", "two"])
        with patch.object(PageObject, "extract_text") as extract:
            for bad in (0, 3, -1, True, 1.0, "2"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    extract_native(self.path, pages=[1, bad])
            self.assertEqual(extract_native(self.path, pages=[]).pages, ())
            extract.assert_not_called()

    def test_protected_even_with_empty_user_password(self):
        for password in ("fictional-only", ""):
            with self.subTest(empty=password == ""):
                write_pdf(self.path, ["Hidden"], password=password)
                self.assert_unreadable("pdf", "protected")

    def test_unknown_encryption_handler_stops_before_password_verification(self):
        write_pdf(self.path, ["Hidden"], password="fictional-only")
        original = self.path.read_bytes()
        self.assertIn(b"/Standard", original)
        self.path.write_bytes(original.replace(b"/Standard", b"/FictionX"))
        with patch("pypdf._reader.Encryption.read") as cipher:
            self.assert_unreadable("pdf", "protected")
            cipher.assert_not_called()

    def assert_unreadable(self, fmt, cause):
        with patch.object(PageObject, "extract_text") as extract, patch("subprocess.Popen") as external:
            expected = DocumentInfo(fmt, None, cause)
            self.assertEqual(inspect_document(self.path), expected)
            result = extract_native(self.path, pages=[1])
            self.assertEqual(result.document, expected)
            self.assertEqual((result.pages, result.characters), ((), 0))
            extract.assert_not_called()
            external.assert_not_called()

    def test_corrupt_input_and_quiet_parser(self):
        self.path.write_bytes(b"%PDF-1.7\nfictional-broken-input\n")
        stderr = StringIO()
        with redirect_stderr(stderr):
            self.assert_unreadable("pdf", "corrupt")
        self.assertEqual(stderr.getvalue(), "")

    def test_archive_renamed_pdf_is_unsupported(self):
        self.path = self.path.with_suffix(".pdf")
        with ZipFile(self.path, "w") as archive:
            archive.writestr("document.pdf", b"%PDF-1.7")
        self.assert_unreadable("unknown", "unsupported")

    def test_raster_images_and_truncated_files(self):
        for suffix, fmt in (("png", "png"), ("jpg", "jpeg")):
            with self.subTest(fmt=fmt):
                data = (FIXTURES / f"pixel.{suffix}").read_bytes()
                self.path.write_bytes(data)
                with patch("subprocess.Popen") as external:
                    result = extract_native(self.path, pages=[1])
                    external.assert_not_called()
                self.assertEqual(result.document, DocumentInfo(fmt, 1, "ready"))
                self.assertEqual(result.pages[0].cause, "insufficient_native_text")
                self.assertEqual(result.characters, 0)
                self.path.write_bytes(data[:-4])
                self.assert_unreadable(fmt, "corrupt")

    def test_mixed_coverage_without_ocr(self):
        write_pdf(self.path, ["Bruma", None, "   "])
        with patch("subprocess.Popen") as external:
            result = extract_native(self.path, pages=[1, 2, 3])
            external.assert_not_called()
        self.assertEqual([p.cause for p in result.pages],
                         ["read", "insufficient_native_text", "insufficient_native_text"])
        self.assertEqual([p.text for p in result.pages], ["Bruma", "", ""])

    def test_unicode_limit_spans_pages_without_splitting_character(self):
        write_pdf(self.path, ["A", "é" * 50_001, "Skip"])
        with patch.object(PageObject, "extract_text", autospec=True,
                          side_effect=PageObject.extract_text) as extract:
            result = extract_native(self.path, pages=[1, 2, 3])
            self.assertEqual(extract.call_count, 2)
        self.assertEqual(result.pages[1].text, "é" * 49_999)
        self.assertEqual([p.cause for p in result.pages], ["read", "truncated", "limit_reached"])
        self.assertEqual(result.limits, ("estimated_tokens",))
        self.assertEqual((result.characters, result.utf8_bytes, result.estimated_tokens),
                         (50_000, 99_999, 25_000))

    def test_exact_and_excess_character_limit(self):
        for count, cause in ((100_000, "read"), (100_001, "truncated")):
            with self.subTest(count=count):
                write_pdf(self.path, ["A" * count])
                result = extract_native(self.path, pages=[1])
                self.assertEqual(result.pages[0].cause, cause)
                self.assertEqual(result.characters, 100_000)
                self.assertEqual(result.estimated_tokens, 25_000)
                self.assertEqual("characters" in result.limits, count > 100_000)
