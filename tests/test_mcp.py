"""dockit_mcp tools: convert, read a range, search, and refuse files it did not create."""
from pathlib import Path
from unittest.mock import patch

import pytest

import dockit_mcp

TEXT_PDF = (Path(__file__).resolve().parent.parent / "packages" / "markitdown" / "tests"
            / "test_files" / "REPAIR-2022-INV-001_multipage.pdf")


def test_convert_read_search_roundtrip():
    summary = dockit_mcp.convert_document(str(TEXT_PDF), ocr="off")
    saved = next(l.split("saved: ", 1)[1] for l in summary.splitlines() if l.startswith("saved: "))
    assert "ZAVA AUTO REPAIR" not in summary  # summary only
    assert "ZAVA AUTO REPAIR" in dockit_mcp.read_converted(saved, 1, 3)
    found = dockit_mcp.search_converted(saved, "zava auto")
    assert not found.startswith("0 match") and "ZAVA AUTO REPAIR" in found


def test_refuses_files_outside_output_folder(tmp_path):
    other = tmp_path / "secret.md"
    other.write_text("x", encoding="utf-8")
    with pytest.raises(dockit_mcp._ToolError):
        dockit_mcp.read_converted(str(other))
    with pytest.raises(dockit_mcp._ToolError):
        dockit_mcp.search_converted(str(other), "x")


def test_bad_inputs():
    with pytest.raises(dockit_mcp._ToolError, match='"offline", "local", "local-full", or "off"'):
        dockit_mcp.convert_document(str(TEXT_PDF), ocr="bogus")
    with pytest.raises(dockit_mcp._ToolError, match="not a file"):
        dockit_mcp.convert_document("no_such_file.pdf")


def test_convert_document_accepts_local_ocr():
    with patch("dockit_cli.convert_one", return_value="ok local") as mock_conv:
        res = dockit_mcp.convert_document(str(TEXT_PDF), ocr="local")
    assert res == "ok local"
    assert mock_conv.call_args[0][2] == "local"

    with patch("dockit_cli.convert_one", return_value="ok full") as mock_conv:
        res_full = dockit_mcp.convert_document(str(TEXT_PDF), ocr="local-full")
    assert res_full == "ok full"
    assert mock_conv.call_args[0][2] == "local-full"

    with patch("dockit_cli.convert_one", side_effect=RuntimeError("Local server at http://localhost:11434/v1 is not reachable")):
        with pytest.raises(dockit_mcp._ToolError, match="not reachable"):
            dockit_mcp.convert_document(str(TEXT_PDF), ocr="local")


def test_search_converted_multi_term_and_stem_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(dockit_mcp, "OUT_DIR", tmp_path)
    md = tmp_path / "report.md"
    md.write_text(
        "\n".join([
            "General waterflood overview and oil properties.",
            "Peak plateau oil rate for Well PN-16 is 4,820 BOPD.",
            "Incremental recovery factor from waterflooding reached 18.7%.",
        ]),
        encoding="utf-8",
    )
    # Exact substring stays supported
    exact = dockit_mcp.search_converted(str(md), "4,820 BOPD")
    assert "1 match(es)" in exact and "2:" in exact

    # Out-of-order multi-term query should rank the best matching line first
    multi = dockit_mcp.search_converted(str(md), "oil rate plateau", max_hits=2)
    assert not multi.startswith("0 match")
    assert multi.splitlines()[1].startswith("2:")

    # Simple inflection ("factors" -> "factor") should still match line 3
    stemmed = dockit_mcp.search_converted(str(md), "recovery factors")
    assert "3:" in stemmed and "18.7%" in stemmed

    # Unrelated query still returns 0 match(es)
    assert dockit_mcp.search_converted(str(md), "zzzznonexistent") == "0 match(es)"


def test_main_registers_atexit_and_returns_exit_code():
    assert callable(getattr(dockit_mcp, "main", None))
    with patch("dockit_mcp.atexit.register") as mock_reg, patch("dockit_mcp.mcp.run", return_value=None):
        rc = dockit_mcp.main()
    assert rc == 0
    mock_reg.assert_called_once_with(dockit_mcp.stop_owned_local_servers)

    with patch("dockit_mcp.atexit.register"), patch("dockit_mcp.mcp.run", return_value=2):
        assert dockit_mcp.main() == 2
