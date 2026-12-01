# DocKit

[![tests](https://github.com/PanaPardede/dockit-toolkit/actions/workflows/tests.yml/badge.svg)](https://github.com/PanaPardede/dockit-toolkit/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

An offline document toolkit for Windows and AI agents. Convert PDFs, Office files, scans, and diagrams to Markdown locally, turn PowerPoint and Word files into PDFs, and merge or compress PDFs in one desktop app, CLI, and MCP server.

![Convert to Text](docs/convert.png)

## What it does

| Interface / Tab | What it does | Needs |
|---|---|---|
| **Convert to Text** | Convert PDF, Word, Excel, PowerPoint, HTML, and images to Markdown or plain text. Copy or save as `.md` / `.txt`. | Nothing extra |
| **PowerPoint to PDF** | Batch-convert `.pptx`, `.ppt`, `.pptm`, and `.pps` files to PDF. | Microsoft PowerPoint |
| **Word to PDF** | Batch-convert `.docx`, `.doc`, `.rtf`, and `.odt` files to PDF. | Microsoft Word |
| **Merge PDF** | Combine PDFs in the order you choose. | Nothing extra |
| **Compress PDF** | Shrink a PDF with three presets while keeping text as crisp vectors. Keeps the original if savings are under 3% and under 500 KB. | Nothing extra |
| **CLI & MCP (`dockit-parse`)** | Convert files locally and return a short heading outline so AI agents read only the lines they need. | Python 3.10+ |

PowerPoint to PDF, Word to PDF, and Merge PDF can also compress their output.

### Scans, diagrams, and OCR

Scanned PDFs and images have no text layer, so plain extraction returns nothing. Choose how DocKit reads them in **Settings** (or via `--ocr` / MCP):

- **Offline OCR** (`offline`, default): runs [RapidOCR](https://github.com/RapidAI/RapidOCR) on CPU. Free, needs no API key and no internet, and only runs on images and PDF pages without text so native PDFs keep their tables. Best for printed text.
- **AI Vision / Local VLM** (`local` or cloud): reads handwriting, charts, diagrams, and complex visual tables, describing visual figures alongside extracted text and tables.
  - **Local (zero cloud uploads):** **Ollama** (`qwen3-vl:2b-instruct`, auto-started on demand), **llama.cpp** (`PaddleOCR-VL-1.6` via `llama-server`, also auto-started if installed + cached), or **LM Studio**. Includes a **Test Connection** check in Settings. Local helpers (`ollama`, `llama-server`, `exiftool`) run silently on Windows without console window flashes.
  - **Cloud providers:** **Google Gemini**, **OpenAI**, **OpenRouter**, **Groq**, **Mistral**, or any OpenAI-compatible **Base URL**. API keys are stored in Windows Credential Manager.
- **Off** (`off`): extract existing text layers only.

![Settings](docs/settings.png)

## Install

### Option 1: download the app

Download `DocKit.exe` (and optionally `dockit-parse.zip` for Claude skills) from the [Releases](https://github.com/PanaPardede/dockit-toolkit/releases) page.

### Option 2: run from source

Requires Windows 10 or 11 and Python 3.10 or newer.

```powershell
git clone https://github.com/PanaPardede/dockit-toolkit.git
cd dockit-toolkit
python -m pip install -r requirements.txt
python -m pip install --no-deps --no-build-isolation -e .   # optional: installs dockit-cli & dockit-mcp entry points
python markitdown_gui.py
```

`DocKit.bat` launches the app without a console window.

## Command line and MCP (Claude / Antigravity)

### CLI

Run via `dockit-cli` (if installed via `pyproject.toml`) or directly with `python dockit_cli.py`:

```powershell
dockit-cli report.pdf scan.pdf --ocr offline
python dockit_cli.py chart.png --ocr local
```

Saves `<name>.md` in `%TEMP%\dockit-parse` (or `--out <dir>`) and prints a short summary with line numbers for headings.

### MCP server

`dockit_mcp.py` (or the `dockit-mcp` entry point) exposes three local [MCP](https://modelcontextprotocol.io) tools:

- `convert_document(path, ocr="offline" | "local" | "off")` — converts on disk and returns a token estimate, saved path, and heading outline.
- `read_converted(file, start_line, max_lines)` — reads a bounded line range from converted files in `%TEMP%\dockit-parse`.
- `search_converted(file, query)` — finds matching lines without loading the full document.

Add this to `claude_desktop_config.json` (Settings > Developer > Edit Config) using either `dockit-mcp` or your Python path, then restart Claude Desktop:

```json
{
  "mcpServers": {
    "dockit": {
      "command": "C:/Path/To/python.exe",
      "args": ["C:/Path/To/dockit-toolkit/dockit_mcp.py"]
    }
  }
}
```
*(If you installed the editable package, you can also set `"command": "dockit-mcp"` with `"args": []`.)*

The companion skill at [skill/dockit-parse/SKILL.md](skill/dockit-parse/SKILL.md) instructs Claude Code, Claude Desktop, and Antigravity to convert documents first instead of loading raw binaries or page images.

## Token-savings research

We evaluated DocKit across six document types (`n=3` seeded trials each, measured with `tiktoken cl100k_base` and `jiwer` WER) comparing naive vision/XML ingestion, direct Python extraction (`pymupdf`, `python-docx`, `python-pptx`, `openpyxl`), Full Markdown, and selective MCP retrieval.

- **Oracle MCP selective retrieval** cut tokens by **99.79%** vs. naive baselines (`407,735 -> 875` tokens) and **95.23%** vs. realistic direct extraction (`18,344 -> 875` tokens), with **18/18** target recovery.
- **Vision-gated files (scanned PDFs and diagrams)** saved **89.6%–93.2%** even when reading Full Markdown (`1.138` WER for `qwen3-vl:2b-instruct` due to descriptive figure/table prose around a short 29-word reference table, with **3/3** target recovery).
- **Known limits:** Full Markdown adds overhead on native-text Office files unless paired with selective reads, and `search_converted` (which uses IDF-stemmed term-overlap fallback) still misses disjoint synonyms, triggering full-document fallback.

Read the full paper in [docs/TOKEN_SAVINGS_RESEARCH.md](docs/TOKEN_SAVINGS_RESEARCH.md) and reproduce the study:

```powershell
python -m pip install -r benchmarks/requirements.txt
python benchmarks/run_token_study.py
```

## Build the .exe

```powershell
python -m pip install -r requirements-dev.txt
python -m PyInstaller DocKit.spec --noconfirm
```

Outputs `dist\DocKit.exe`. Run `create_shortcuts.bat` to add Start Menu and Desktop shortcuts.

## Tests

```powershell
python -m pytest tests/ -q                                                  # app, CLI, MCP, and provider tests
python -m pytest packages/markitdown-ocr/tests/ -q                          # OCR plugin tests
python -m pytest packages/markitdown/tests/test_module_misc.py -k exiftool -q  # Windows ExifTool no-window tests
```

Stress fixtures (~105 MB) are generated on demand:

```powershell
python tests/stress/generate_stress_data.py
python -m pytest tests/stress/ -v
```

## Project layout

```text
markitdown_gui.py        Desktop app (5 Tkinter tabs + Settings + Ollama auto-start)
pdf_optimizer.py         Standalone PDF compression engine (zero GUI imports)
dockit_cli.py            CLI converter printing token estimates and heading outlines
dockit_mcp.py            Local MCP stdio server (convert, search, line-range read)
pyproject.toml           PEP 621 package metadata and dockit-cli / dockit-mcp entry points
skill/dockit-parse/      Uploadable Claude/agent skill pointing to MCP and CLI
benchmarks/              Reproducible token-savings benchmark and JSON results (v1, v2)
docs/                    Research paper (TOKEN_SAVINGS_RESEARCH.md) and UI screenshots
packages/markitdown      Document-to-Markdown library (modified fork)
packages/markitdown-ocr  RapidOCR + AI Vision OCR plugin (modified fork)
tests/                   Unit, integration, CLI, MCP, provider, and stress tests
DocKit.spec              PyInstaller build configuration
```

## Privacy

- File conversion, RapidOCR, PDF merging, and PDF compression stay on your machine.
- With AI Vision enabled against Ollama, `llama-server`, or LM Studio, images stay local. Cloud providers only receive images when explicitly selected.
- Logs are written to `%LOCALAPPDATA%\MarkItDown\logs`.

## Credits and license

DocKit is released under the [MIT License](LICENSE).

`packages/markitdown` and `packages/markitdown-ocr` are modified copies of [microsoft/markitdown](https://github.com/microsoft/markitdown) (MIT, Copyright (c) Microsoft Corporation). Offline OCR uses [RapidOCR](https://github.com/RapidAI/RapidOCR) (Apache-2.0) and PaddleOCR models (Apache-2.0). DocKit is not affiliated with or endorsed by Microsoft.
