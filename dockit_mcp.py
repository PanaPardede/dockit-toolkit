"""DocKit as a local MCP server, for Claude Desktop and other MCP clients.

Run by the client over stdio:  python dockit_mcp.py

Tools: convert_document (file -> Markdown on disk + short summary),
read_converted (line range) and search_converted (find text), so the assistant
loads only the parts of a large document that it needs.
"""

import atexit
import logging
import math
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Literal

logging.disable(logging.INFO)  # stdout is the protocol channel; keep libraries quiet

import dockit_cli
from markitdown_gui import stop_owned_local_servers

try:
    from mcp.server.mcpserver import MCPServer as _Server  # mcp 2.x
    from mcp.server.mcpserver.exceptions import ToolError as _ToolError
except ImportError:
    from mcp.server.fastmcp import FastMCP as _Server  # mcp 1.x
    try:
        from mcp.server.fastmcp.exceptions import ToolError as _ToolError
    except ImportError:
        _ToolError = RuntimeError

OUT_DIR = Path(tempfile.gettempdir()) / "dockit-parse"
mcp = _Server("dockit")


def _converted_file(file: str) -> Path:
    p = Path(file).expanduser().resolve()
    if OUT_DIR.resolve() not in p.parents or not p.is_file():
        raise _ToolError("Only files made by convert_document can be read. Convert the document first.")
    return p


@mcp.tool()
def convert_document(path: str, ocr: Literal["offline", "local", "local-full", "off"] = "offline") -> str:
    """Convert a PDF, Word, Excel, PowerPoint or image file on this computer to Markdown.

    OCR modes:
    - "offline" (default): fast CPU OCR for printed scans and images.
    - "local": hybrid local VLM (native text + AI Vision descriptions on embedded figures + scanned/tiled PDF pages).
    - "local-full": forces full-page local VLM on every PDF page (for corrupted font/math PDFs).
    - "off": skip OCR and read embedded text only.

    Returns a short summary with the saved path, size, estimated tokens and a heading outline with
    line numbers. Read the result with read_converted or search_converted instead of asking for the whole text.
    """
    if ocr not in ("offline", "local", "local-full", "off"):
        raise _ToolError('ocr must be "offline", "local", "local-full", or "off"')
    src = Path(path).expanduser()
    if not src.is_file():
        raise _ToolError(f"not a file: {src}")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        return dockit_cli.convert_one(src, OUT_DIR, ocr)
    except Exception as exc:
        raise _ToolError(str(exc)) from exc


@mcp.tool()
def read_converted(file: str, start_line: int = 1, max_lines: int = 200) -> str:
    """Read a line range of a Markdown file made by convert_document (line numbers start at 1)."""
    lines = _converted_file(file).read_text(encoding="utf-8").splitlines()
    start = max(1, start_line)
    chunk = lines[start - 1 : start - 1 + max(1, min(max_lines, 1000))]
    end = start + len(chunk) - 1
    return f"lines {start}-{end} of {len(lines)}\n" + "\n".join(chunk)


def _tokens(text: str) -> set[str]:
    terms = set()
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if len(w) < 2:
            continue
        for suf in ("ing", "es", "ed", "s"):
            if len(w) - len(suf) >= 4 and w.endswith(suf):
                w = w[: -len(suf)]
                break
        terms.add(w)
    return terms


def _ranked_term_hits(lines: list[str], query: str) -> list[str]:
    """Rank lines by IDF-weighted stemmed term overlap when exact substring search finds nothing."""
    terms = _tokens(query)
    if not terms:
        return []
    line_terms = [_tokens(l) for l in lines]
    df = Counter(t for lt in line_terms for t in terms if t in lt)
    n_lines = max(len(lines), 1)
    min_hits = max(1, (len(terms) + 1) // 2)
    scored: list[tuple[float, int, str]] = []
    for idx, (line, lt) in enumerate(zip(lines, line_terms), 1):
        matched = [t for t in terms if t in lt]
        if len(matched) < min_hits:
            continue
        score = sum(math.log((n_lines + 1.0) / (df[t] + 0.5)) for t in matched)
        scored.append((score, idx, line))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [f"{idx}: {line[:200]}" for _, idx, line in scored]


@mcp.tool()
def search_converted(file: str, query: str, max_hits: int = 20) -> str:
    """Case-insensitive text search in a Markdown file made by convert_document. Returns 'line: text'."""
    lines = _converted_file(file).read_text(encoding="utf-8").splitlines()
    q = query.lower()
    hits = [f"{n}: {l[:200]}" for n, l in enumerate(lines, 1) if q in l.lower()]
    if not hits:
        hits = _ranked_term_hits(lines, query)
    shown = hits[: max(1, max_hits)]
    return f"{len(hits)} match(es)" + ("\n" + "\n".join(shown) if shown else "")


def main() -> int:
    atexit.register(stop_owned_local_servers)
    return mcp.run() or 0


if __name__ == "__main__":
    sys.exit(main())
