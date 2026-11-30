# Token Savings Research: DocKit as a Local Document Pre-processor for LLM Agents

**Repository:** [PanaPardede/dockit-toolkit](https://github.com/PanaPardede/dockit-toolkit)  
**Date:** 2026-11-30  
**Reproducible script:** [`benchmarks/run_token_study.py`](../benchmarks/run_token_study.py)

---

## Abstract

LLM agents that ingest documents naively — either by rendering PDFs as full-page images or by feeding raw Office XML to the model — consume enormous numbers of tokens, most of which carry formatting overhead rather than information.

This study benchmarks **DocKit**, a local document pre-processing tool, across six representative document types. DocKit converts files to clean Markdown on the user's machine (100% offline for OCR) and exposes the results through an MCP server. We compare three ingestion strategies:

| Strategy | Description |
|---|---|
| **A — Naive** | PDF pages as vision images (Anthropic token formula); Office files as raw unzipped XML |
| **B — DocKit Full MD** | Full Markdown conversion read by the agent |
| **C — DocKit MCP Selective** | `convert_document` summary + `search_converted` for a targeted query |

Strategy C (MCP Selective) is the recommended workflow and is what `/dockit-parse` implements by default. Strategy B still saves significantly over naive ingestion. Strategy A is the baseline that most agents fall back to without a pre-processor.

---

## Methodology

### Corpus

Six document files were generated programmatically by the benchmark script using a fixed random seed, making results fully reproducible on any machine. Ground truth was verified by checking that a specific numeric target value was correctly recovered in the output.

| # | Document | Pages / Slides / Rows | Ground Truth Target |
|---|---|---|---|
| 1 | Long PDF (20-page technical report) | 20 pages | `4,820 BOPD` in Section 16 |
| 2 | Scanned PDF (image-only, no text layer) | 3 pages | `1,945` in page 2 |
| 3 | Diagram / Table PNG | 1 image | `1,420` BOPD in table |
| 4 | PowerPoint (12 slides) | 12 slides | `62.4 MMSTB` in slide 9 |
| 5 | Word Report (8 sections) | ~50 paragraphs | `18.7%` in Section 6 |
| 6 | Excel Workbook (3 sheets, 150 rows) | 150 rows × 5 columns | `412.5` NPV in 2035 |

### Token Counting

- **Naive PDF / PNG:** Anthropic's published [Vision token formula](https://docs.anthropic.com/en/docs/build-with-claude/vision): `ceil(W × H / 750)` after scaling the longest edge to ≤ 1 568 px. Each PDF page counts as one image.
- **Naive Office (PPTX / DOCX / XLSX):** Total character length of all XML and `.rels` entries in the unzipped archive, divided by 4 (GPT-4 / Claude approximation of 4 chars per token).
- **DocKit Markdown:** `estimate_tokens()` from `markitdown_gui.py` (char-count / 4 approximation, consistent with the naive denominator).
- **MCP Selective:** `convert_document` summary output + `search_converted` top-3 hit snippet.

### OCR Modes

| Mode | Engine | Cloud? | Use case |
|---|---|---|---|
| `offline` | RapidOCR (CPU) | No | Printed-text scans |
| `local` | Ollama `qwen3-vl:2b-instruct` on RTX 3050 (6 GB) | No | Diagrams, charts, visual tables |
| `off` | None | N/A | Native-text Office files |

The `local` mode uses `ensure_local_ollama_running()` to auto-start Ollama if it is not already running. No API key is ever required; all processing stays on the user's machine.

---

## Results

| Document | OCR Mode | Naive Tokens | DocKit Full MD | DocKit MCP Selective | Savings (Selective) | Local Time | Ground Truth |
|---|---|---:|---:|---:|---:|---:|:---:|
| Long PDF (20 pages) | `offline` | 46,340 | 13,631 | 57 | **99.9%** | 3.85 s | PASS |
| Scanned PDF (3 pages, no text) | `offline` | 3,168 | 134 | 65 | **97.9%** | 7.07 s | PASS |
| Diagram / Table PNG (local VLM) | `local` | 1,056 | 40 | 74 | **93.0%** | 26.77 s | PASS |
| PowerPoint (12 slides) | `off` | 26,160 | 1,209 | 171 | **99.3%** | 0.30 s | PASS |
| Word Report (8 sections) | `off` | 206,122 | 1,150 | 142 | **99.9%** | 0.43 s | PASS |
| Excel Workbook (3 sheets, 150 rows) | `off` | 11,996 | 1,418 | 90 | **99.2%** | 0.17 s | PASS |
| **Total** | | **294,842** | **17,582** | **599** | **99.8%** | — | **6/6** |

### Summary Statistics

| Metric | Value |
|---|---|
| Total naive token budget | 294,842 |
| Total after DocKit Full MD | 17,582 (94.0% saved) |
| Total after DocKit MCP Selective | 599 (99.8% saved) |
| Documents with 100% ground-truth recovery | 6 / 6 |
| All processing local (no cloud) | Yes |

---

## Discussion

### Why Office XML is so Wasteful

A Word `.docx` file is a ZIP archive containing many XML files. The 8-section Word report used in this benchmark has a naive token count of **206,122** — nearly the entire context window of most cloud LLMs — because every paragraph, style, revision mark, and namespace declaration is encoded as XML tags. After DocKit strips this to clean Markdown, the same content fits in **1,150 tokens** (a **99.9% reduction**). The agent can read the entire document and find the target value at a tiny fraction of the original cost.

### PDF Vision Tokens Scale with Page Count

A 20-page PDF rendered as full-page Anthropic vision images costs ~**46,340 tokens** — more than GPT-4-32k's context if the document were longer. DocKit's offline OCR (RapidOCR, CPU-only) extracts the text layer in **3.85 seconds** and reduces this to **13,631 tokens** for the full Markdown, or just **57 tokens** when the agent uses `search_converted` to retrieve only the section it needs.

### Scanned PDFs and Local VLM

Scanned PDFs have no text layer, so a naive agent must send each page as an image. DocKit's offline RapidOCR handles printed text well and reduces the 3-page scanned PDF from **3,168** to **134 tokens**. For images containing charts, diagrams, or complex visual tables, the `local` mode calls `qwen3-vl:2b-instruct` via Ollama on the local GPU. The 1,420 BOPD value in the table PNG was correctly extracted in **26.77 seconds** at **40 tokens** (vs. 1,056 naive vision tokens) — no cloud upload, no API key.

### The MCP Selective Workflow is the Real Win

The deepest saving comes from the MCP workflow: `convert_document` returns a compact summary (file size, estimated tokens, an outline of headings with line numbers), and the agent calls `search_converted` only for the specific fact it needs. This keeps the agent's context window nearly empty regardless of how large the source document is, and means a 50 MB DOCX file and a 2-page memo both cost roughly the same number of tokens to query.

### Limitations

- **Token estimates use the 4-chars-per-token approximation**, not a true tokenizer. Real savings may vary slightly by model and language (CJK text tokenizes differently). The approximation is consistent across naive and DocKit counts, so relative comparisons are valid.
- **The `local` VLM mode is slower** (27 s for a single image on RTX 3050 6 GB). This is a one-time cost paid locally; subsequent reads of the converted Markdown are free. For speed-critical workflows, `offline` RapidOCR is faster but handles visual content less well.
- **DocKit Full MD still transfers more tokens than Selective for large documents.** The selective MCP workflow should be preferred for documents > ~2,000 tokens (the threshold the `/dockit-parse` skill uses to decide whether to read the full file or only search it).
- **Ground truth is synthetic.** Real documents may have more complex layouts, multilingual text, or low-quality scans that reduce OCR accuracy.

---

## Recommendations for AI Agent Developers

1. **Always pre-process documents locally** before sending to a cloud LLM. Even the Full MD strategy saves 94% of tokens on average.
2. **Use the MCP Selective workflow** (`convert_document` → inspect outline → `search_converted` or `read_converted` by line range) for documents > 2,000 tokens.
3. **Choose the right OCR mode:** `offline` for printed text, `local` for diagrams and charts, `off` for native-text Office files.
4. **Local VLM is worth it for visual content.** The 27-second local inference on a mid-range GPU eliminates the need to upload images to a cloud API and costs zero cloud tokens.
5. **The `/dockit-parse` skill** implements this workflow automatically for Claude Desktop, Claude Code, and Antigravity via the `dockit` MCP server.

---

## Reproducing This Study

Requirements: Python 3.13, all packages in `requirements.txt`, and (for the `local` VLM test) [Ollama](https://ollama.com) with `qwen3-vl:2b-instruct` pulled.

```powershell
# From the repo root:
python benchmarks/run_token_study.py
# Results are saved to benchmarks/results.json and printed as a Markdown table.
```

The script generates all test documents programmatically in a temporary directory. No external data files are needed.

---

## Files

| File | Description |
|---|---|
| [`benchmarks/run_token_study.py`](../benchmarks/run_token_study.py) | Reproducible benchmark script |
| [`benchmarks/results.json`](../benchmarks/results.json) | Raw JSON results from the last run |
| [`docs/TOKEN_SAVINGS_RESEARCH.md`](TOKEN_SAVINGS_RESEARCH.md) | This report |
