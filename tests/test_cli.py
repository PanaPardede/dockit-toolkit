"""dockit_cli: converts to a file and prints a short summary, never the whole text."""
from pathlib import Path
from unittest.mock import MagicMock, patch

import dockit_cli
import markitdown_gui
from markitdown_ocr import OCRAuthError

TEXT_PDF = (Path(__file__).resolve().parent.parent / "packages" / "markitdown" / "tests"
            / "test_files" / "REPAIR-2022-INV-001_multipage.pdf")


def test_converts_to_file_and_prints_summary(tmp_path, capsys):
    assert dockit_cli.main([str(TEXT_PDF), "--out", str(tmp_path), "--ocr", "off"]) == 0
    out = capsys.readouterr().out
    saved = tmp_path / f"{TEXT_PDF.name}.md"
    assert "ZAVA AUTO REPAIR" in saved.read_text(encoding="utf-8")
    assert "tokens" in out and str(saved) in out
    assert "ZAVA AUTO REPAIR" not in out  # summary only, not the content


def test_missing_file_fails_without_crashing(tmp_path, capsys):
    assert dockit_cli.main([str(tmp_path / "nope.pdf"), "--out", str(tmp_path)]) == 1
    assert "FAILED" in capsys.readouterr().out


def test_local_ocr_mode_resolves_local_vlm_settings(tmp_path, capsys):
    seen = {}

    class _FakeMd:
        def convert(self, p):
            return type("R", (), {"markdown": "Local VLM output"})()

    def _fake_create(settings, *a, **kw):
        seen.update(settings)
        return _FakeMd(), None, True

    with patch("markitdown_gui.create_markitdown_instance", side_effect=_fake_create):
        rc = dockit_cli.main([
            str(TEXT_PDF), "--out", str(tmp_path), "--ocr", "local",
            "--vlm-url", "http://localhost:8080/v1", "--vlm-model", "PaddleOCR-VL-1.6",
        ])
    assert rc == 0
    assert seen["ai_vision_enabled"] is True
    assert seen["base_url"] == "http://localhost:8080/v1"
    assert seen["model"] == "PaddleOCR-VL-1.6"
    assert "Local VLM output" in (tmp_path / f"{TEXT_PDF.name}.md").read_text(encoding="utf-8")


def test_local_ocr_fatal_error_exits_1_with_hint(tmp_path, capsys):
    class _ErrMd:
        def convert(self, p):
            raise OCRAuthError("AI Vision request rejected: down. Local server at http://localhost:11434/v1 is not reachable.")

    with patch("markitdown_gui.create_markitdown_instance", return_value=(_ErrMd(), None, True)):
        rc = dockit_cli.main([str(TEXT_PDF), "--out", str(tmp_path), "--ocr", "local"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAILED:" in out and "not reachable" in out


def test_resolve_local_vlm_settings_cloud_vs_local_settings():
    markitdown_gui.save_settings({"provider": "openai", "model": "gpt-4o", "base_url": "https://api.openai.com/v1"})
    cfg = dockit_cli.resolve_local_vlm_settings()
    assert cfg["provider"] == "ollama"
    assert cfg["base_url"] == dockit_cli.DEFAULT_LOCAL_URL
    assert cfg["model"] == dockit_cli.DEFAULT_LOCAL_MODEL

    markitdown_gui.save_settings({
        "provider": "llama_cpp", "model": "PaddleOCR-VL-1.6", "base_url": "http://localhost:8080/v1"
    })
    cfg2 = dockit_cli.resolve_local_vlm_settings()
    assert cfg2["provider"] == "llama_cpp"
    assert cfg2["base_url"] == "http://localhost:8080/v1"
    assert cfg2["model"] == "PaddleOCR-VL-1.6"


def test_unicode_filename_and_local_vlm_used_for_office_docs(tmp_path, capsys):
    src = tmp_path / "résumé_日本語.txt"
    src.write_text("# 概要\n\nCafé résumé\n", encoding="utf-8")
    assert dockit_cli.main([str(src), "--out", str(tmp_path), "--ocr", "off"]) == 0
    saved = tmp_path / f"{src.name}.md"
    assert "Café résumé" in saved.read_text(encoding="utf-8")
    assert src.name in capsys.readouterr().out

    fake_conv = MagicMock()
    fake_conv.converter.ocr_service.images_sent = 2
    fake_md = MagicMock(_converters=[fake_conv])
    fake_md.convert.return_value = type("R", (), {"markdown": "diagram text"})()
    docx_dummy = tmp_path / "deck.docx"
    docx_dummy.write_bytes(b"placeholder")
    with patch("markitdown_gui.create_markitdown_instance", return_value=(fake_md, None, True)):
        rc = dockit_cli.main([str(docx_dummy), "--out", str(tmp_path), "--ocr", "local"])
    assert rc == 0
    assert "Local VLM used" in capsys.readouterr().out


def test_local_full_flag_sets_pdf_full_page(tmp_path, capsys):
    seen = {}

    class _FakeMd:
        def convert(self, p):
            return type("R", (), {"markdown": "Full page VLM"})()

    def _fake_create(settings, *a, **kw):
        seen.update(settings)
        return _FakeMd(), None, True

    with patch("markitdown_gui.create_markitdown_instance", side_effect=_fake_create):
        rc = dockit_cli.main([str(TEXT_PDF), "--out", str(tmp_path), "--ocr", "local-full"])
    assert rc == 0
    assert seen["ai_vision_enabled"] is True
    assert seen["pdf_full_page"] is True
    assert "Local VLM used" in capsys.readouterr().out
