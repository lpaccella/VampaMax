from io import BytesIO
import os
from pathlib import Path
import struct
import sys
import tempfile
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zlib import crc32

from processor import ocr
from processor.documents import inspect_document
from processor.tests.fixtures.samples import write_pdf


FIXTURES = Path(__file__).with_name("fixtures")


class OcrTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # Keep intermediates under the test's private directory, including on failure.
        self.enterContext(patch.object(tempfile, "tempdir", str(self.work)))
        self.path = self.work / "input"

    def test_scanned_pdf(self):
        result = ocr.read_document(FIXTURES / "scanned.pdf", pages=[1, 2, 3], ocr_if_needed=True)
        self.assertEqual((result.pages_read, result.document.page_count), (3, 3))
        self.assertFalse(result.partial)
        self.assertIsNone(result.interruption)
        for page in result.pages:
            self.assertEqual((page.method, page.cause), ("ocr", "read"))
            self.assertIn("Fictional Orchid", page.text)
            self.assertNotIn("Fictional", repr(page))
        self.assertEqual(list(self.work.iterdir()), [])

    def test_mixed_pdf_reports_two_read_pages_out_of_three(self):
        with patch.object(ocr, "_run_tool", wraps=ocr._run_tool) as tool:
            result = ocr.read_document(FIXTURES / "mixed.pdf", pages=[1, 2, 3], ocr_if_needed=True)
        self.assertEqual((result.pages_read, result.document.page_count), (2, 3))
        self.assertTrue(result.partial)
        self.assertIsNone(result.interruption)
        self.assertEqual([(p.number, p.method, p.cause) for p in result.pages],
                         [(1, "native", "read"), (2, "ocr", "read"), (3, "ocr", "illegible")])
        self.assertEqual(result.pages[0].text, "Native Juniper")
        self.assertIn("Fictional Orchid", result.pages[1].text)
        self.assertEqual(result.pages[2].text, "")
        calls = [call.args[0] for call in tool.call_args_list]
        self.assertEqual([args[0] for args in calls], ["pdftoppm", "tesseract", "pdftoppm", "tesseract"])
        self.assertEqual([args[1:5] for args in calls[::2]], [["-f", "2", "-l", "2"], ["-f", "3", "-l", "3"]])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_png_and_jpeg_without_a_filename_extension(self):
        for suffix in ("png", "jpeg"):
            with self.subTest(format=suffix), patch.object(ocr, "_run_tool", wraps=ocr._run_tool) as tool:
                self.path.write_bytes((FIXTURES / f"orchid.{suffix}").read_bytes())
                result = ocr.read_document(self.path, pages=[1], ocr_if_needed=True)
                self.assertEqual((result.document.format, result.pages_read, result.partial), (suffix, 1, False))
                self.assertEqual(result.pages[0].method, "ocr")
                self.assertIn("Fictional Orchid", result.pages[0].text)
                self.assertEqual(tool.call_count, 1)
                self.assertEqual(tool.call_args.args[0], ["tesseract", str(self.path), "stdout", "-l", "spa+eng", "tsv"])

    def test_only_selected_scanned_page_reaches_tools(self):
        with patch.object(ocr, "_run_tool", wraps=ocr._run_tool) as tool:
            result = ocr.read_document(FIXTURES / "mixed.pdf", pages=[2, 2], ocr_if_needed=True)
        self.assertEqual([(p.number, p.method) for p in result.pages], [(2, "ocr")])
        self.assertEqual(result.pages_read, 1)
        self.assertTrue(result.partial)
        self.assertEqual(tool.call_count, 2)
        self.assertEqual(tool.call_args_list[0].args[0][1:5], ["-f", "2", "-l", "2"])

    def test_zero_ocr_for_pending_empty_native_only_invalid_and_protected(self):
        with patch.object(ocr, "_run_tool") as tool:
            write_pdf(self.path, [None] * 10)
            self.assertEqual(inspect_document(self.path).page_count, 10)
            self.assertEqual(ocr.read_document(self.path, pages=[], ocr_if_needed=True).pages, ())
            result = ocr.read_document(self.path, pages=[2, 4], ocr_if_needed=False)
            self.assertEqual([p.cause for p in result.pages], ["insufficient_native_text"] * 2)
            result = ocr.read_document(FIXTURES / "mixed.pdf", pages=[1], ocr_if_needed=True)
            self.assertEqual(result.pages_read, 1)
            with self.assertRaises(ValueError):
                ocr.read_document(self.path, pages=[1, 11], ocr_if_needed=True)
            write_pdf(self.path, [None], password="")
            result = ocr.read_document(self.path, pages=[1], ocr_if_needed=True)
            self.assertEqual((result.document.cause, result.pages_read, result.pages), ("protected", 0, ()))
        tool.assert_not_called()

    def test_confidence_uses_scored_words_and_preserves_line_order(self):
        def row(confidence, word, line=1):
            return f"5\t1\t1\t1\t{line}\t1\t0\t0\t1\t1\t{confidence}\t{word}\n".encode()

        for rows, expected in (
            (row(40, "First") + row(70, "Second") + row(-1, "Other", line=2), ("First Second\nOther", "low")),
            (row(50, "First") + row(70, "Second"), ("First Second", "normal")),
            (row(-1, "Orchid") + row("NaN", "Juniper"), ("Orchid Juniper", "unknown")),
            (row(70, "   "), ("", None)),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(ocr._recognize(BytesIO(rows), deadline=monotonic() + 5), expected)

    def test_native_and_ocr_share_utf8_budget(self):
        write_pdf(self.path, ["é" * 49_999, None, None])
        with patch.object(ocr, "_ocr_page", return_value=("AéB", "normal")) as recognize:
            result = ocr.read_document(self.path, pages=[1, 2, 3], ocr_if_needed=True)
        self.assertEqual([p.cause for p in result.pages], ["read", "truncated", "limit_reached"])
        self.assertEqual(result.pages[1].text, "A")
        self.assertEqual((result.characters, result.utf8_bytes, result.estimated_tokens), (50_000, 99_999, 25_000))
        self.assertEqual(result.limits, ("estimated_tokens",))
        self.assertTrue(result.partial)
        recognize.assert_called_once()

    def test_rejects_oversized_image_before_decoding(self):
        data = bytearray((FIXTURES / "orchid.png").read_bytes())
        struct.pack_into(">II", data, 16, 20_000, 20_000)
        struct.pack_into(">I", data, 29, crc32(data[12:29]))
        self.path.write_bytes(data)
        with patch.object(ocr, "_run_tool") as tool:
            result = ocr.read_document(self.path, pages=[1], ocr_if_needed=True)
        self.assertEqual((result.interruption, result.pages_read), ("memory_limit", 0))
        self.assertEqual(result.pages[0].cause, "memory_limit")
        tool.assert_not_called()

    def test_no_rasterizer_when_space_or_time_already_exhausted(self):
        for deadline, disk_blocks, expected in (
            (None, 0, "space_limit"),
            (0, 100_000, "timeout"),
        ):
            with (self.subTest(expected=expected),
                  patch.object(os, "statvfs", return_value=SimpleNamespace(f_bavail=disk_blocks, f_frsize=4096)),
                  patch("subprocess.Popen") as process):
                result = ocr.read_document(
                    FIXTURES / "scanned.pdf", pages=[1, 2], ocr_if_needed=True, deadline=deadline,
                )
                process.assert_not_called()
            self.assertEqual(result.interruption, expected)
            self.assertEqual([p.cause for p in result.pages], [expected, "not_processed"])
            self.assertEqual(list(self.work.iterdir()), [])

    def test_page_time_limit_kills_subprocess_and_cleans_raster(self):
        pid_file = self.work / "pid"
        script = f"import os, pathlib, time; pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(20)"
        self.assert_interrupted_tool(script, "timeout", page_seconds=1)
        pid = int(pid_file.read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_subprocess_file_limit_stops_attempt_and_cleans_raster(self):
        self.assert_interrupted_tool("import os; os.write(1, b'x' * 8192); os.write(1, b'x')",
                                     "space_limit", file_bytes=8192)

    @unittest.skipUnless(sys.platform == "linux", "The processor enforces address-space limits on Linux")
    def test_subprocess_memory_limit_stops_attempt_and_cleans_raster(self):
        self.assert_interrupted_tool("bytearray(96 * 1024**2)", "memory_limit", memory_bytes=64 * 1024**2)

    def assert_interrupted_tool(self, script, expected, *, page_seconds=30, file_bytes=ocr.TOOL_FILE_BYTES,
                                memory_bytes=ocr.TOOL_MEMORY_BYTES):
        actual_run = ocr._run_tool

        def synthetic_tool(args, output, **kwargs):
            self.assertEqual(args[0], "pdftoppm")
            return actual_run([sys.executable, "-c", script], output, **kwargs)

        with (patch.object(ocr, "_run_tool", side_effect=synthetic_tool) as run,
              patch.object(ocr, "PAGE_SECONDS", page_seconds),
              patch.object(ocr, "TOOL_FILE_BYTES", file_bytes),
              patch.object(ocr, "TOOL_MEMORY_BYTES", memory_bytes)):
            result = ocr.read_document(FIXTURES / "scanned.pdf", pages=[1, 2, 3], ocr_if_needed=True)
        run.assert_called_once()
        self.assertEqual(result.interruption, expected)
        self.assertEqual(result.pages_read, 0)
        self.assertEqual([p.cause for p in result.pages], [expected, "not_processed", "not_processed"])
        self.assertEqual(list(self.work.glob("ocr-*")), [])
