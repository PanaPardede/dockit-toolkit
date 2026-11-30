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
    with pytest.raises(dockit_mcp._ToolError, match='"offline", "local", or "off"'):
        dockit_mcp.convert_document(str(TEXT_PDF), ocr="bogus")
    with pytest.raises(dockit_mcp._ToolError, match="not a file"):
        dockit_mcp.convert_document("no_such_file.pdf")


def test_convert_document_accepts_local_ocr():
    with patch("dockit_cli.convert_one", return_value="ok local") as mock_conv:
        res = dockit_mcp.convert_document(str(TEXT_PDF), ocr="local")
    assert res == "ok local"
    assert mock_conv.call_args[0][2] == "local"

    with patch("dockit_cli.convert_one", side_effect=RuntimeError("Local server at http://localhost:11434/v1 is not reachable")):
        with pytest.raises(dockit_mcp._ToolError, match="not reachable"):
            dockit_mcp.convert_document(str(TEXT_PDF), ocr="local")
