"""AI Vision error handling: fatal errors stop the conversion, transient ones stay visible."""
import io
import threading
import unittest
from unittest.mock import MagicMock

from PIL import Image
from markitdown import MarkItDown

from markitdown_ocr import (
    LLMVisionOCRService,
    OCRAuthError,
    OCRCancelledError,
    OCRQuotaExceededError,
)
from markitdown_gui import _find_cause, create_markitdown_instance


def _png(size=(200, 200), fmt="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, format=fmt)
    buf.seek(0)
    return buf


class _HttpError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status_code = status


def _service(side_effect=None, reply="hello"):
    client = MagicMock()
    if side_effect:
        client.chat.completions.create.side_effect = side_effect
    else:
        client.chat.completions.create.return_value.choices = [
            MagicMock(message=MagicMock(content=reply))]
    return LLMVisionOCRService(client, "m"), client


class TestOcrService(unittest.TestCase):
    def test_ok(self):
        svc, _ = _service(reply=" text ")
        self.assertEqual(svc.extract_text(_png()).text, "text")

    def test_auth_error_is_fatal(self):
        for status in (400, 401, 403, 404):
            svc, _ = _service(_HttpError(status))
            with self.assertRaises(OCRAuthError):
                svc.extract_text(_png())

    def test_quota_is_fatal(self):
        svc, _ = _service(_HttpError(429))
        with self.assertRaises(OCRQuotaExceededError):
            svc.extract_text(_png())

    def test_transient_error_leaves_visible_marker(self):
        svc, _ = _service(TimeoutError("slow"))
        res = svc.extract_text(_png())
        self.assertIn("AI Vision failed", res.text)
        self.assertIn("TimeoutError", res.text)

    def test_cancel_skips_api_call(self):
        svc, client = _service()
        svc.cancel_event = threading.Event()
        svc.cancel_event.set()
        with self.assertRaises(OCRCancelledError):
            svc.extract_text(_png())
        client.chat.completions.create.assert_not_called()

    def test_progress_callback_counts_images(self):
        seen = []
        svc, _ = _service()
        svc.on_progress = seen.append
        svc.extract_text(_png()); svc.extract_text(_png())
        self.assertEqual(seen, [1, 2])

    def test_max_image_pixels_downscales_4k_image(self):
        import base64
        svc, client = _service(reply="ok")
        svc.max_image_pixels = 1_300_000
        svc.extract_text(_png(size=(3000, 2000)))
        url = client.chat.completions.create.call_args[1]["messages"][0]["content"][1]["image_url"]["url"]
        raw = base64.b64decode(url.split(",", 1)[1])
        with Image.open(io.BytesIO(raw)) as out_im:
            self.assertLessEqual(out_im.width * out_im.height, 1_300_000)

    def test_exif_transpose_is_applied(self):
        import base64
        buf = io.BytesIO()
        im = Image.new("RGB", (200, 100), "white")
        exif = im.getexif()
        exif[274] = 6  # Orientation: 90 deg CW -> becomes 100x200
        im.save(buf, format="JPEG", exif=exif.tobytes())
        buf.seek(0)
        svc, client = _service(reply="ok")
        svc.extract_text(buf)
        url = client.chat.completions.create.call_args[1]["messages"][0]["content"][1]["image_url"]["url"]
        raw = base64.b64decode(url.split(",", 1)[1])
        with Image.open(io.BytesIO(raw)) as out_im:
            self.assertLess(out_im.width, out_im.height)

    def test_ollama_passes_num_ctx_and_paddle_uses_task_prefixes(self):
        ollama_client = MagicMock()
        ollama_client.base_url = "http://localhost:11434/v1/"
        ollama_client.chat.completions.create.return_value.choices = [MagicMock(message=MagicMock(content="done"))]
        LLMVisionOCRService(ollama_client, "qwen3-vl:2b-instruct").extract_text(_png())
        kw = ollama_client.chat.completions.create.call_args[1]
        self.assertEqual(kw["extra_body"], {"options": {"num_ctx": 4096, "repeat_penalty": 1.15}})
        self.assertEqual(kw["temperature"], 0.0)
        self.assertEqual(kw["max_tokens"], 2048)

        paddle_client = MagicMock()
        paddle_client.base_url = "http://localhost:8080/v1/"
        paddle_client.chat.completions.create.side_effect = [
            MagicMock(choices=[MagicMock(message=MagicMock(content="text"))]),
            MagicMock(choices=[MagicMock(message=MagicMock(content="| a | b |"))]),
            MagicMock(choices=[MagicMock(message=MagicMock(content="chart"))]),
        ]
        res = LLMVisionOCRService(paddle_client, "PaddleOCR-VL-1.6").extract_text(_png())
        self.assertEqual(paddle_client.chat.completions.create.call_count, 3)
        self.assertEqual(paddle_client.chat.completions.create.call_args_list[0][1]["temperature"], 0.0)
        self.assertEqual(res.text, "text\n\n| a | b |\n\nchart")

    def test_local_connection_error_has_actionable_hint(self):
        class APIConnectionError(Exception):
            pass
        svc, client = _service(side_effect=APIConnectionError("refused"))
        client.base_url = "http://localhost:11434/v1"
        with self.assertRaises(OCRAuthError) as ctx:
            svc.extract_text(_png())
        self.assertIn("not reachable", str(ctx.exception))

    def test_standalone_webp_routes_through_llm_vision_with_cancel(self):
        import tempfile, os
        client = MagicMock()
        client.chat.completions.create.return_value.choices = [MagicMock(message=MagicMock(content="webp ok"))]
        ev = threading.Event()
        seen = []
        md = MarkItDown(
            enable_plugins=True,
            llm_client=client,
            llm_model="qwen3-vl:2b",
            ocr_cancel_event=ev,
            ocr_progress_callback=seen.append,
        )
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "chart.webp")
            Image.new("RGB", (120, 120), "white").save(p, format="WEBP")
            res = md.convert(p)
        self.assertEqual(res.markdown.strip(), "webp ok")
        self.assertEqual(seen, [1])

    def test_standalone_image_does_not_swallow_cancel_or_retry_auth(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as td:
            for ext, fmt in ((".png", "PNG"), (".jpg", "JPEG")):
                p = os.path.join(td, f"scan{ext}")
                Image.new("RGB", (80, 80), "white").save(p, format=fmt)

                client = MagicMock()
                ev = threading.Event()
                ev.set()
                md = MarkItDown(enable_plugins=True, llm_client=client, llm_model="m", ocr_cancel_event=ev)
                with self.assertRaises(OCRCancelledError):
                    md.convert(p)
                client.chat.completions.create.assert_not_called()

                auth_client = MagicMock()
                auth_client.chat.completions.create.side_effect = _HttpError(401)
                md_auth = MarkItDown(enable_plugins=True, llm_client=auth_client, llm_model="m")
                with self.assertRaises(OCRAuthError):
                    md_auth.convert(p)
                self.assertEqual(auth_client.chat.completions.create.call_count, 1)

    def test_paddle_progress_dedup_mid_cancel_and_strict_client_fallback(self):
        # Single on_progress([1]), dedup identical task outputs, and strict (model, messages) signature
        seen = []
        calls = []

        class _StrictCompletions:
            def create(self, model, messages):
                calls.append(messages[0]["content"][0]["text"])
                reply = "dup" if len(calls) < 3 else "chart"
                return MagicMock(choices=[MagicMock(message=MagicMock(content=reply))])

        paddle_client = MagicMock()
        paddle_client.base_url = "http://localhost:8080/v1/"
        paddle_client.chat.completions = _StrictCompletions()
        svc = LLMVisionOCRService(paddle_client, "PaddleOCR-VL-1.6", on_progress=seen.append)
        res = svc.extract_text(_png())
        self.assertEqual(seen, [1])
        self.assertEqual(res.text, "dup\n\nchart")

        # Strict TypeError fallback also works for Ollama
        ollama_calls = []

        class _StrictOllama:
            def create(self, model, messages):
                ollama_calls.append(model)
                return MagicMock(choices=[MagicMock(message=MagicMock(content="ok"))])

        ol_client = MagicMock()
        ol_client.base_url = "http://localhost:11434/v1/"
        ol_client.chat.completions = _StrictOllama()
        self.assertEqual(LLMVisionOCRService(ol_client, "qwen3-vl:2b").extract_text(_png()).text, "ok")
        self.assertEqual(ollama_calls, ["qwen3-vl:2b"])

        # Mid-loop cancellation after first Paddle task
        ev = threading.Event()
        mid_client = MagicMock()
        mid_client.base_url = "http://localhost:8080/v1/"

        def _cancel_after_first(**kw):
            ev.set()
            return MagicMock(choices=[MagicMock(message=MagicMock(content="first"))])

        mid_client.chat.completions.create.side_effect = _cancel_after_first
        with self.assertRaises(OCRCancelledError):
            LLMVisionOCRService(mid_client, "PaddleOCR-VL-1.6", cancel_event=ev).extract_text(_png())
        self.assertEqual(mid_client.chat.completions.create.call_count, 1)

    def test_local_not_found_error_has_pull_hint(self):
        class NotFoundError(Exception):
            status_code = 404
        svc, client = _service(side_effect=NotFoundError("not found"))
        client.base_url = "http://localhost:11434/v1"
        with self.assertRaises(OCRAuthError) as ctx:
            svc.extract_text(_png())
        self.assertIn("ollama pull", str(ctx.exception))

    def test_alpha_modes_composite_white_and_corrupt_stream_falls_back(self):
        import base64
        for mode, fmt, img, save_kw in (
            ("RGBA", "PNG", Image.new("RGBA", (40, 40), (0, 0, 0, 0)), {}),
            ("LA", "PNG", Image.new("LA", (40, 40), (0, 0)), {}),
            ("PA", "TIFF", Image.new("PA", (40, 40), (0, 0)), {}),
            ("P", "PNG", Image.new("RGBA", (40, 40), (0, 0, 0, 0)).convert("P"), {"transparency": 0}),
        ):
            buf = io.BytesIO()
            img.save(buf, format=fmt, **save_kw)
            buf.seek(0)
            svc, client = _service(reply="ok")
            svc.extract_text(buf)
            url = client.chat.completions.create.call_args[1]["messages"][0]["content"][1]["image_url"]["url"]
            with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as out_im:
                r, g, b = out_im.getpixel((20, 20))
                self.assertGreater(min(r, g, b), 245, msg=f"mode={mode} pixel={(r, g, b)}")

        svc, client = _service(reply="raw")
        res = svc.extract_text(io.BytesIO(b"not-a-valid-image"))
        self.assertEqual(res.text, "raw")
        url = client.chat.completions.create.call_args[1]["messages"][0]["content"][1]["image_url"]["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"))

    def test_standalone_bmp_and_tiff_route_through_llm_vision(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as td:
            for ext, fmt in ((".bmp", "BMP"), (".tif", "TIFF"), (".tiff", "TIFF")):
                p = os.path.join(td, f"scan{ext}")
                Image.new("RGB", (60, 60), "white").save(p, format=fmt)
                client = MagicMock()
                client.chat.completions.create.return_value.choices = [
                    MagicMock(message=MagicMock(content=f"ok {ext}"))
                ]
                md = MarkItDown(enable_plugins=True, llm_client=client, llm_model="qwen3-vl:2b")
                res = md.convert(p)
                self.assertEqual(res.markdown.strip(), f"ok {ext}")

    def test_hybrid_pdf_skips_vlm_on_text_pages_and_scans_short_pages_unless_full_mode(self):
        import tempfile, os, pymupdf
        with tempfile.TemporaryDirectory() as td:
            # Page 1: rich native text (>= 80 chars), no images -> native text, 0 VLM calls
            p_rich = os.path.join(td, "rich.pdf")
            doc = pymupdf.open()
            page = doc.new_page()
            rich_text = "Chapter 14 Principles of Waterflooding. Primary oil recovery and secondary injection methods."
            page.insert_text((50, 50), rich_text)
            doc.save(p_rich)
            doc.close()

            client = MagicMock()
            client.chat.completions.create.return_value.choices = [
                MagicMock(message=MagicMock(content="FULL PAGE VISION"))
            ]
            md = MarkItDown(enable_plugins=True, llm_client=client, llm_model="qwen3-vl:2b-instruct")
            res = md.convert(p_rich)
            self.assertIn("Principles of Waterflooding", res.markdown)
            self.assertEqual(client.chat.completions.create.call_count, 0)

            # Force full-page mode -> triggers full-page VLM even on rich text page
            md_full = MarkItDown(
                enable_plugins=True, llm_client=client, llm_model="qwen3-vl:2b-instruct",
                ocr_pdf_full_page=True,
            )
            res_full = md_full.convert(p_rich)
            self.assertIn("FULL PAGE VISION", res_full.markdown)
            self.assertEqual(client.chat.completions.create.call_count, 1)

            # Scanned / sparse page (< 80 chars) -> triggers full-page VLM automatically
            p_scan = os.path.join(td, "scan.pdf")
            doc2 = pymupdf.open()
            p2 = doc2.new_page()
            p2.insert_text((50, 50), "Header")
            doc2.save(p_scan)
            doc2.close()
            client.chat.completions.create.reset_mock()
            res_scan = md.convert(p_scan)
            self.assertIn("*[Image OCR]\nFULL PAGE VISION\n[End OCR]*", res_scan.markdown)
            self.assertEqual(client.chat.completions.create.call_count, 1)

    def test_hybrid_pdf_analyzes_embedded_figures_with_context_and_dedups_repeated_logos(self):
        import tempfile, os, pymupdf
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "book_fig.pdf")
            doc = pymupdf.open()
            fig_buf = io.BytesIO()
            Image.new("RGB", (240, 180), (20, 90, 200)).save(fig_buf, format="PNG")
            logo_buf = io.BytesIO()
            Image.new("RGB", (100, 100), (220, 40, 40)).save(logo_buf, format="PNG")

            p1 = doc.new_page()
            p1.insert_text((50, 50), "Section 14.1 Fractional Flow Analysis and Buckley-Leverett displacement theory.")
            p1.insert_image(pymupdf.Rect(50, 90, 290, 270), stream=fig_buf.getvalue())
            p1.insert_text((50, 290), "FIGURE 14-2 Fractional flow curve showing breakthrough saturation.")
            p1.insert_image(pymupdf.Rect(450, 40, 550, 140), stream=logo_buf.getvalue())

            p2 = doc.new_page()
            p2.insert_text((50, 50), "Continuation of waterflood calculations for five-spot patterns in sandstone reservoirs.")
            p2.insert_image(pymupdf.Rect(450, 40, 550, 140), stream=logo_buf.getvalue())
            doc.save(p)
            doc.close()

            seen_prompts = []

            def _reply(**kw):
                seen_prompts.append(kw["messages"][0]["content"][0]["text"])
                return MagicMock(choices=[MagicMock(message=MagicMock(content="Plot of fw vs Sw"))])

            client = MagicMock()
            client.chat.completions.create.side_effect = _reply
            md = MarkItDown(enable_plugins=True, llm_client=client, llm_model="qwen3-vl:2b-instruct")
            res = md.convert(p)

            # Page 1: figure + logo = 2 VLM calls; Page 2: duplicate logo is skipped -> total 2 calls!
            self.assertEqual(client.chat.completions.create.call_count, 2)
            self.assertTrue(any("FIGURE 14-2" in pr for pr in seen_prompts))
            self.assertIn("**[Figure Description]**", res.markdown)
            self.assertIn("Plot of fw vs Sw", res.markdown)

    def test_office_docs_use_figure_description_context_and_hash_dedup(self):
        import tempfile, os
        import docx
        import pptx
        import openpyxl
        from pptx.util import Inches

        logo_buf = io.BytesIO()
        Image.new("RGB", (120, 120), (10, 150, 80)).save(logo_buf, format="PNG")
        fig_buf = io.BytesIO()
        Image.new("RGB", (220, 140), (150, 40, 200)).save(fig_buf, format="PNG")

        with tempfile.TemporaryDirectory() as td:
            # 1) PPTX: repeated logo on 2 slides + figure -> only 2 VLM calls, slide title context
            ppt_path = os.path.join(td, "slides.pptx")
            prs = pptx.Presentation()
            for idx, title_txt in enumerate(("Reservoir Overview", "Waterflood Results")):
                sl = prs.slides.add_slide(prs.slide_layouts[1])
                sl.shapes.title.text = title_txt
                sl.shapes.add_picture(io.BytesIO(logo_buf.getvalue()), Inches(0.5), Inches(1.5), width=Inches(1))
                if idx == 1:
                    sl.shapes.add_picture(io.BytesIO(fig_buf.getvalue()), Inches(2.0), Inches(1.5), width=Inches(2))
            prs.save(ppt_path)

            prompts = []

            def _reply(**kw):
                prompts.append(kw["messages"][0]["content"][0]["text"])
                return MagicMock(choices=[MagicMock(message=MagicMock(content="Diagram shows oil bank"))])

            client = MagicMock()
            client.chat.completions.create.side_effect = _reply
            md = MarkItDown(enable_plugins=True, llm_client=client, llm_model="qwen3-vl:2b-instruct")
            res_ppt = md.convert(ppt_path)
            self.assertEqual(client.chat.completions.create.call_count, 2)
            self.assertIn("**[Figure Description]**", res_ppt.markdown)
            self.assertTrue(any("Waterflood Results" in pr for pr in prompts))

            # 2) DOCX: repeated identical image -> 1 VLM call, surrounding text in prompt
            doc_path = os.path.join(td, "doc.docx")
            d = docx.Document()
            d.add_paragraph("Figure 1: Permeability cross-plot")
            d.add_picture(io.BytesIO(fig_buf.getvalue()))
            d.add_paragraph("Repeated header logo below")
            d.add_picture(io.BytesIO(fig_buf.getvalue()))
            d.save(doc_path)
            prompts.clear()
            client.chat.completions.create.reset_mock()
            res_doc = md.convert(doc_path)
            self.assertEqual(client.chat.completions.create.call_count, 1)
            self.assertIn("**[Figure Description]**", res_doc.markdown)
            self.assertTrue(any("Permeability cross-plot" in pr for pr in prompts))

            # 3) XLSX: sheet name context + figure block + dedup
            xlsx_path = os.path.join(td, "book.xlsx")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "WaterfloodData"
            ws["A1"] = "Rate"
            ws["B1"] = 500
            img1 = openpyxl.drawing.image.Image(io.BytesIO(fig_buf.getvalue()))
            img2 = openpyxl.drawing.image.Image(io.BytesIO(fig_buf.getvalue()))
            ws.add_image(img1, "D2")
            ws.add_image(img2, "D10")
            wb.save(xlsx_path)
            prompts.clear()
            client.chat.completions.create.reset_mock()
            res_xlsx = md.convert(xlsx_path)
            self.assertEqual(client.chat.completions.create.call_count, 1)
            self.assertIn("**[Figure Description]**", res_xlsx.markdown)
            self.assertTrue(any("WaterfloodData" in pr for pr in prompts))

    def test_hybrid_pdf_preserves_word_spaces_and_skips_rotated_char_explosion(self):
        import tempfile, os, pymupdf
        from markitdown_ocr._ocr_service import FIGURE_VISION_PROMPT

        self.assertIn("no Markdown #", FIGURE_VISION_PROMPT)
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "rotated_caption.pdf")
            doc = pymupdf.open()
            page = doc.new_page()
            fig_buf = io.BytesIO()
            Image.new("RGB", (200, 140), (30, 120, 210)).save(fig_buf, format="PNG")
            page.insert_text((50, 50), "Principles of Waterflooding Chapter 14 oil recovery methods and pressure maintenance.")
            page.insert_image(pymupdf.Rect(50, 90, 250, 230), stream=fig_buf.getvalue())
            page.insert_text((320, 220), "Rotated Caption Vertical", rotate=90)
            doc.save(p)
            doc.close()

            client = MagicMock()
            client.chat.completions.create.return_value.choices = [
                MagicMock(message=MagicMock(content="Text: Axis X\nVisual: Waterflood schematic."))
            ]
            md = MarkItDown(enable_plugins=True, llm_client=client, llm_model="qwen3-vl:2b-instruct")
            res = md.convert(p)
            self.assertIn("Principles of Waterflooding Chapter 14", res.markdown)
            single_char_lines = [ln for ln in res.markdown.splitlines() if len(ln.strip()) == 1]
            self.assertLessEqual(len(single_char_lines), 1)

    def test_vlm_collapses_repetition_loops(self):
        long_dup = "- The diagram shows layers of sedimentary rock and trapped oil.\n"
        looped = "Title\n" + ("1\n" * 40) + ("[UNREADABLE]\n" * 30) + (long_dup * 2) + "End"
        svc, _ = _service(reply=looped)
        res = svc.extract_text(_png())
        self.assertLessEqual(res.text.splitlines().count("1"), 3)
        self.assertLessEqual(res.text.splitlines().count("[UNREADABLE]"), 1)
        self.assertEqual(res.text.count(long_dup.strip()), 1)
        self.assertIn("Title", res.text)
        self.assertIn("End", res.text)

    def test_vlm_collapses_repeated_multiline_blocks_and_preserves_legit_lines(self):
        block = "Zone A\nPorosity 18%\nSw 32%"
        # Consecutive + near-consecutive repeats (with blank line and 1 stray line) collapse to 1 copy
        looped = f"Header\n{block}\n\n{block}\nNote\n{block}\nFooter"
        svc, _ = _service(reply=looped)
        res = svc.extract_text(_png())
        self.assertEqual(res.text.count("Zone A"), 1)
        self.assertEqual(res.text.count("Porosity 18%"), 1)
        self.assertIn("Header", res.text)
        self.assertIn("Note", res.text)
        self.assertIn("Footer", res.text)

        # Legitimate Markdown table lines (2-line pairs) and distant identical blocks (> max_gap) stay intact
        legit = (
            "| Well | Rate |\n| --- | --- |\n| W-1 | 100 |\n| W-1 | 100 |\n"
            "Section 1\nItem X\nItem Y\nItem Z\n"
            "Detail 1\nDetail 2\nDetail 3\nDetail 4\nDetail 5\n"
            "Section 2\nItem X\nItem Y\nItem Z"
        )
        svc2, _ = _service(reply=legit)
        res2 = svc2.extract_text(_png())
        self.assertEqual(res2.text.count("| W-1 | 100 |"), 2)
        self.assertEqual(res2.text.count("Item X"), 2)

    def test_vlm_collapses_4plus_line_block_across_larger_gap(self):
        from markitdown_ocr._ocr_service import _dedupe_repeated_lines

        b4 = "Zone B\nNet Pay 12 m\nPhi 22%\nK 140 md"
        gap6 = "\n".join(f"Note {i}" for i in range(1, 7))
        text4 = f"{b4}\n{gap6}\n{b4}"
        res4 = _dedupe_repeated_lines(text4)
        self.assertEqual(res4.count("Zone B"), 1)

        # 3-line block with a 6-line gap (>4) stays intact
        b3 = "Row A\nRow B\nRow C"
        res3 = _dedupe_repeated_lines(f"{b3}\n{gap6}\n{b3}")
        self.assertEqual(res3.count("Row A"), 2)

        # 4-line block with a 9-line gap (>8) and table rows stay intact
        gap9 = "\n".join(f"Detail {i}" for i in range(1, 10))
        res_far = _dedupe_repeated_lines(f"| W | Q |\n| - | - |\n| W-2 | 250 |\n| W-2 | 250 |\n{b4}\n{gap9}\n{b4}")
        self.assertEqual(res_far.count("| W-2 | 250 |"), 2)
        self.assertEqual(res_far.count("Zone B"), 2)

    def test_tiled_pdf_renders_once_per_page_for_offline_ocr(self):
        import tempfile, os, pymupdf
        from markitdown_ocr._pdf_converter_with_ocr import PdfConverterWithOCR
        from markitdown_ocr._ocr_service import OCRResult
        from markitdown import StreamInfo

        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "tiled_slide.pdf")
            doc = pymupdf.open()
            page = doc.new_page(width=800, height=600)
            page.insert_text((40, 40), "1")
            tile = io.BytesIO()
            Image.new("RGB", (60, 500), (10, 60, 160)).save(tile, format="PNG")
            tile_bytes = tile.getvalue()
            for k in range(15):
                x0 = k * 50
                page.insert_image(pymupdf.Rect(x0, 0, x0 + 50, 580), stream=tile_bytes)
            doc.save(p)
            doc.close()

            svc = MagicMock()
            svc.extract_text.return_value = OCRResult(text="SLIDE TEXT", backend_used="rapidocr")
            with open(p, "rb") as f:
                md = PdfConverterWithOCR(ocr_service=svc).convert(f, StreamInfo(extension=".pdf")).markdown
            self.assertIn("SLIDE TEXT", md)
            self.assertEqual(svc.extract_text.call_count, 1)


class TestGuiHelpers(unittest.TestCase):
    def test_find_cause_walks_chain_and_attempts(self):
        inner = OCRAuthError("bad key")
        att = MagicMock(exc_info=(type(inner), inner, None))
        outer = Exception("conversion failed")
        outer.attempts = [att]
        self.assertIs(_find_cause(outer, "OCRAuthError"), inner)
        self.assertIs(_find_cause(outer, "OCRFatalError"), inner)  # matches base class
        self.assertIsNone(_find_cause(outer, "OCRCancelledError"))

    def test_instance_passes_cancel_event_and_custom_url(self):
        ev = threading.Event()
        md, err, ai = create_markitdown_instance({
            "ai_vision_enabled": True, "api_key": "x", "provider": "openai",
            "model": "my-model", "base_url": "http://localhost:11434/v1"}, ev)
        self.assertIsNone(err)
        self.assertTrue(ai)
        services = [c.converter.ocr_service for c in md._converters
                    if getattr(c.converter, "ocr_service", None)]
        self.assertTrue(services)
        self.assertIs(services[0].cancel_event, ev)
        self.assertEqual(services[0].model, "my-model")
        self.assertEqual(str(services[0].client.base_url), "http://localhost:11434/v1/")
        self.assertFalse(services[0].full_page_pdf)

        md2, err2, _ = create_markitdown_instance({
            "ai_vision_enabled": True, "api_key": "x", "provider": "openai",
            "model": "my-model", "pdf_full_page": True}, ev)
        self.assertIsNone(err2)
        services2 = [c.converter.ocr_service for c in md2._converters
                     if getattr(c.converter, "ocr_service", None)]
        self.assertTrue(services2[0].full_page_pdf)


if __name__ == "__main__":
    unittest.main()
