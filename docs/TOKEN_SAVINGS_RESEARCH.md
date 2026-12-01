# Local Document Pre-Processing and Selective MCP Retrieval for Token-Efficient LLM Agents: A Rigorous Empirical Evaluation of DocKit

**Repository:** [PanaPardede/dockit-toolkit](https://github.com/PanaPardede/dockit-toolkit)  
**Date:** 2026-11-30  
**Benchmark Script (v2):** [`benchmarks/run_token_study.py`](../benchmarks/run_token_study.py)  
**Raw Results:** [`benchmarks/results_v2.json`](../benchmarks/results_v2.json) (supersedes v1 [`benchmarks/results.json`](../benchmarks/results.json))

---

## Abstract

Large Language Model (LLM) agents frequently ingest heterogeneous documents—PDFs, scanned images, and Office archives—either by rendering pages as vision inputs or by passing unparsed structural markup, incurring substantial token overhead, latency, and attention degradation ("lost in the middle"). **DocKit** is a local-first document pre-processing toolkit and Model Context Protocol (MCP) server built on Microsoft's MarkItDown, combining native text extraction (`off`), CPU-based offline OCR (`offline` via RapidOCR), and local GPU Vision-Language Model inference (`local` via Ollama `qwen3-vl:2b-instruct` or `llama.cpp` `PaddleOCR-VL-1.6`) with selective retrieval tools (`convert_document`, `search_converted`, `read_converted`).

In this study, we present a methodologically revised evaluation (v2) of DocKit across six document types ($n=3$ seeded trials per type; 18 total runs) that addresses key limitations of preliminary single-sample benchmarks: strawman baselines, character-count token approximations, missing OCR accuracy metrics, and unexamined retrieval-oracle assumptions. Our primary contributions are:

- **Exact BPE Tokenization & Approximation Audit:** Using `tiktoken` (`cl100k_base`), we quantify the Tokeniser Accuracy Gap (TAG) of the common `chars/4` heuristic, showing it underestimates raw Office XML by **36.4%–45.6%** and Markdown tables by **58.0%**.
- **Dual-Baseline Evaluation (Naive vs. Realistic):** Correcting a $2\times$ PDF rasterization inflation in v1 and introducing realistic direct-extraction baselines (`pymupdf`, `python-docx`, `python-pptx`, `openpyxl`), we show that DocKit's *Full Markdown* mode yields **0% to −39.2%** savings over direct Python text extraction on native-text Office/PDF files, whereas *Vision-gated* documents (scanned PDFs and diagram PNGs) still achieve **89.6%–93.2%** reduction.
- **Oracle vs. Non-Oracle Retrieval Analysis:** Under oracle keyword queries, MCP selective retrieval achieves **99.79%** aggregate token reduction against naive baselines ($407{,}735 \to 875$ tokens) and **95.23%** against realistic baselines ($18{,}344 \to 875$ tokens) with **18/18 (100%)** target recovery. However, under lexically mismatched (non-oracle) queries, `search_converted` achieves **0/18** direct hits, triggering full-document fallback and resulting in **−4.1% to −42.9%** token expansion on native-text files relative to direct extraction.
- **Extraction Fidelity (WER) & Hardware Latency:** Using `jiwer`, we measure **0.000** Word Error Rate (WER) on native PDFs and DOCX, **0.035–0.104** WER on XLSX/PPTX, **0.276 ± 0.009** WER on RapidOCR scanned PDFs, and **1.138 ± 0.000** WER on `qwen3-vl:2b-instruct` diagram PNGs (8.65 ± 7.60 s, reflecting insertion-heavy descriptive formatting around a 29-word table).

---

## 1. Introduction

Modern agentic workflows routinely require LLMs to inspect, cross-reference, and extract facts from enterprise documents—technical reports, scanned forms, spreadsheets, and slide decks. Despite frontier context windows expanding to 128K–1M tokens, naively stuffing entire documents into the prompt remains economically and cognitively suboptimal. Autoregressive prefill scales linearly in compute and Key-Value (KV) cache memory (Kaplan et al., 2020; Kwon et al., 2023), inflating API billing and time-to-first-token, while empirical evaluations demonstrate severe "lost-in-the-middle" accuracy degradation when target facts reside deep inside long contexts (Liu et al., 2024).

DocKit addresses this bottleneck by decoupling **document parsing** from **agent context consumption**. Rather than uploading raw binaries or page images to a cloud LLM, DocKit converts files locally to structured Markdown and exposes three MCP tools (Anthropic, 2024): `convert_document` (returns metadata and a heading outline), `search_converted` (case-insensitive lexical search with IDF-stemmed term-overlap fallback), and `read_converted` (bounded line-range reads).

Earlier internal benchmarking (v1) reported a headline **99.8%** token reduction across six synthetic documents ($n=1$ per type). A rigorous methodological audit identified critical flaws in that preliminary design: (i) raw unzipped Office XML is a strawman baseline rarely used in production; (ii) a $2\times$ page-dimension multiplier inflated the PDF vision baseline; (iii) `chars/4` approximations conflated display heuristics with scientific measurement; (iv) no OCR error rate was measured; and (v) selective retrieval was evaluated exclusively with oracle queries. To establish a scientifically defensible characterization of DocKit, we formulate three research questions:

- **RQ1 (Token & Cost Efficiency):** How much does DocKit's local Markdown conversion and MCP selective retrieval reduce exact `cl100k_base` token consumption relative to both *naive* (vision/raw-XML) and *realistic* (direct Python text extraction) baselines?
- **RQ2 (Extraction Fidelity):** What Word Error Rate (WER) and ground-truth recovery rate do DocKit's `off`, `offline` (RapidOCR), and `local` (`qwen3-vl:2b-instruct`) modes achieve?
- **RQ3 (Retrieval Realism & Oracle Confound):** To what extent do MCP selective savings depend on oracle query knowledge, and what is the token penalty when lexical search misses?

---

## 2. Related Work

### 2.1 LLM Context Compression and Cost of Context
Prompt and context compression methods trade minimal information loss for substantial token reduction. **LLMLingua** (Jiang et al., 2023a) and **LLMLingua-2** (Jiang et al., 2024) use small budget-aware language models to prune low-saliency tokens, achieving $2\text{--}5\times$ compression with $<5\%$ downstream loss, while **LongLLMLingua** (Jiang et al., 2023b) introduces question-aware pruning for long-document QA. **Selective Context** (Li et al., 2023) prunes tokens via self-information, **RECOMP** (Xu et al., 2024) trains extractive/abstractive compressors over retrieved passages, and **MemWalker** (Chen et al., 2023) builds hierarchical summary trees traversed at query time. At the systems level, **StreamingLLM** (Xiao et al., 2024) and **PagedAttention** (Kwon et al., 2023) demonstrate that KV-cache memory—not arithmetic FLOPs—constrains long-context throughput, while Luccioni et al. (2023) show inference energy scales roughly linearly with sequence length. Unlike learned token-pruning methods, DocKit performs *structural* compression (stripping binary/XML/raster overhead prior to tokenization) and *agentic* selective reading.

### 2.2 Retrieval-Augmented Generation (RAG)
Selective document reading is structurally equivalent to single-document RAG (Lewis et al., 2020). Dense bi-encoders such as **Sentence-BERT** (Reimers & Gurevych, 2019), sparse learned representations such as **SPLADE** (Formal et al., 2021), and late-interaction retrievers such as **ColBERTv2** (Khattab & Zaharia, 2020; Santhanam et al., 2022) optimize the recall-versus-token-budget frontier, while **RAPTOR** (Sarthi et al., 2024) organizes summaries into multi-granularity trees. Evaluation frameworks such as **RAGAS** (Es et al., 2023) and **BEIR** (Thakur et al., 2021) emphasize that retrieval failure rates of 10–30% are common on out-of-domain queries—directly motivating our non-oracle ablation.

### 2.3 Document-to-Text Extraction and Local VLM OCR
Converting PDFs and Office files to clean text spans rule-based parsers (**PDFMiner**, Shinyama et al.; **pdfplumber**, Singer-Vine), hybrid layout pipelines (**Marker** and **Surya**, Paruchuri, 2024; **Unstructured.io**; **MarkItDown**, Microsoft, 2024), end-to-end vision-encoder-decoder transformers (**Donut**, Kim et al., 2022; **Nougat**, Blecher et al., 2023), and cloud APIs (**Amazon Textract**, **Azure Document Intelligence**). For local, privacy-preserving OCR on consumer GPUs, quantized Vision-Language Models—including **LLaVA** (Liu et al., 2023a), **Qwen-VL / Qwen2-VL / Qwen3-VL** (Bai et al., 2023; Wang et al., 2024), **PaddleOCR-VL / PP-DocBee**, and **Moondream**—run via **llama.cpp** and **Ollama**, benchmarked on suites such as **OCRBench** (Liu et al., 2023b).

### 2.4 Agentic Tool Use and MCP
**ReAct** (Yao et al., 2023), **Toolformer** (Schick et al., 2023), and **WebGPT** (Nakano et al., 2022) established that interleaving reasoning with targeted tool calls outperforms bulk context stuffing. The **Model Context Protocol (MCP)** (Anthropic, 2024) standardizes this pattern over JSON-RPC 2.0, enabling DocKit to expose `convert_document`, `search_converted`, and `read_converted` as deterministic agent tools.

---

## 3. Methodology

### 3.1 System Under Test
DocKit wraps Microsoft's MarkItDown with a local OCR plugin (`markitdown-ocr`) and an MCP stdio server (`dockit_mcp.py`). Three OCR modes are evaluated:
- `off`: Native text/XML parsing via `pymupdf`, `python-docx`, `python-pptx`, and `openpyxl`.
- `offline`: CPU-only RapidOCR (ONNX-wrapped PaddleOCR) for scanned PDFs and image-heavy pages.
- `local`: Local VLM inference via Ollama (`qwen3-vl:2b-instruct`, 4-bit quantized) on an NVIDIA RTX 3050 (6 GB VRAM), requiring zero cloud API calls.

### 3.2 Corpus Design and Baseline Corrections (v1 $\to$ v2)
To address v1's single-sample ($n=1$) limitation, we generate $n=3$ distinct synthetic documents per category (seeds 0, 1, 2; 18 documents total), varying page/slide/row counts, target numeric values, section/slide/row indices, and filler text. All documents use petroleum engineering domain templates (e.g., `BOPD`, `MMSTB`, `NPV`).

Crucially, we correct two baseline distortions from v1:
1. **PDF Vision Dimension Fix:** v1 multiplied A4 page dimensions by $2\times$ (`595*2 x 842*2`), inflating Anthropic's vision token formula ($\lceil (W \cdot H) / 750 \rceil$ after longest-edge $\le 1568\text{ px}$) from ~668 to 2,317 tokens/page. v2 uses standard 72 dpi A4 dimensions (`595 x 842` px).
2. **Realistic Non-DocKit Baseline:** Alongside the *Naive* baseline (Anthropic vision tokens for PDF/PNG; raw unzipped XML for Office files), we implement a *Realistic* baseline representing what a competent engineer builds without DocKit: direct text extraction via `pymupdf.Page.get_text()`, `python-docx`, `python-pptx`, and `openpyxl` for native-text files, while retaining Anthropic vision tokens for image-only scanned PDFs and PNGs (where direct text extraction yields zero tokens).

### 3.3 Exact Tokenization and Tokeniser Accuracy Gap (TAG)
We replace `estimate_tokens()` (`chars/4`) with exact BPE token counts from `tiktoken` (`cl100k_base`). To quantify the error of v1's heuristic, we compute the Tokeniser Accuracy Gap:
$$\text{TAG} = \frac{|T_{\text{char4}} - T_{\text{cl100k}}|}{T_{\text{cl100k}}} \times 100\%$$

### 3.4 Extraction Fidelity (WER) and Retrieval Realism
We compute Word Error Rate (WER) via `jiwer` between the known ground-truth source text and the extracted Markdown after stripping Markdown formatting symbols (`#*`|_=~>`) and collapsing whitespace. Note that structural additions (e.g., slide titles or sheet headers) are penalized by WER even when semantic content is preserved.

To isolate the **oracle retrieval confound**, we evaluate `search_converted(..., max_hits=3)` under two conditions:
- **Oracle Query:** Exact substring present in the target sentence (e.g., `PN-12`, `OOIP`, `recovery factor`).
- **Non-Oracle Query:** Plausible domain-synonym query that does *not* lexically match the target (e.g., `maximum daily hydrocarbon output plateau`, `in-place oil volume`, `sweep efficiency percentage`). Upon a lexical miss (`0 match(es)`), the simulated agent pays the token cost of the initial `convert_document` summary, the empty `search_converted` response, and a fallback full-document read.

### 3.5 Statistical Protocol and Sample Size Note
With $n=3$ trials per stratum, we report **mean $\pm$ sample standard deviation** ($s$). For binary target recovery (18/18 overall, 3/3 per stratum), we note that exact Clopper-Pearson 95% confidence intervals remain wide at small $n$ (e.g., $[29.2\%, 100\%]$ for $3/3$; $[81.5\%, 100\%]$ for $18/18$). A formal power analysis ($\alpha=0.05$, power $=0.80$, worst-case proportion $p=0.93$, margin of error $E=\pm 5\text{ pp}$) indicates **$n = \lceil 1.96^2 \cdot 0.0651 / 0.05^2 \rceil = 100$** valid documents (recommended **$n=120$** per stratum to absorb 15–20% parsing failures) are required for publication-grade confidence intervals on real-world corpora.

---

## 4. Results

### 4.1 Token Consumption and Reduction Across Baselines ($n=3$ per stratum)

Table 1 reports exact `cl100k_base` token counts (mean $\pm$ std) across all six document types.

| Document Type ($n=3$) | OCR Mode | Naive (`cl100k`) | Realistic (`cl100k`) | DocKit Full MD | Oracle MCP | Non-Oracle MCP | Time (s) |
|---|---|---:|---:|---:|---:|---:|---:|
| Long PDF (16–24 pages) | `offline` | $13{,}360 \pm 2{,}672$ | $9{,}848 \pm 1{,}987$ | $10{,}206 \pm 2{,}060$ | **$77 \pm 0$** | $10{,}253 \pm 2{,}060$ | $1.59 \pm 0.63$ |
| Scanned PDF (2–4 pages) | `offline` | $3{,}168 \pm 1{,}056$ | $3{,}168 \pm 1{,}056$ | $216 \pm 73$ | **$107 \pm 9$** | $302 \pm 82$ | $4.99 \pm 0.80$ |
| Diagram / Table PNG | `local` | $1{,}056 \pm 0$ | $1{,}056 \pm 0$ | $110 \pm 0$ | **$103 \pm 0$** | $158 \pm 0$ | $8.65 \pm 7.60$ |
| PowerPoint (10–14 slides) | `off` | $41{,}126 \pm 1{,}430$ | $917 \pm 152$ | $1{,}013 \pm 168$ | **$252 \pm 28$** | $1{,}243 \pm 196$ | $0.09 \pm 0.01$ |
| Word Report (6–10 sections) | `off` | $326{,}913 \pm 518$ | $929 \pm 230$ | $937 \pm 232$ | **$178 \pm 25$** | $1{,}094 \pm 257$ | $0.47 \pm 0.01$ |
| Excel Workbook (120–180 rows) | `off` | $22{,}112 \pm 3{,}210$ | $2{,}426 \pm 450$ | $3{,}378 \pm 630$ | **$158 \pm 0$** | $3{,}464 \pm 630$ | $0.11 \pm 0.01$ |
| **Aggregate (Sum of Means)** | | **$407{,}735$** | **$18{,}344$** | **$15{,}860$** | **$875$** | **$16{,}514$** | — |

### 4.2 Token Reduction Rates, WER, and Tokeniser Accuracy Gap (TAG)

Table 2 summarizes percentage reductions against both baselines, extraction WER, and the `chars/4` approximation error (TAG).

| Document Type | Oracle vs. Naive (%) | Oracle vs. Realistic (%) | Non-Oracle vs. Naive (%) | Non-Oracle vs. Realistic (%) | WER (mean $\pm$ std) | TAG Full MD (%) | TAG Naive (%) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Long PDF | $99.41 \pm 0.12$ | $99.19 \pm 0.17$ | $23.26 \pm 0.34$ | $-4.12 \pm 0.10$ | $0.000 \pm 0.000$ | 10.24 | 0.00 |
| Scanned PDF | $96.41 \pm 0.96$ | $96.41 \pm 0.96$ | $90.32 \pm 0.68$ | $90.32 \pm 0.68$ | $0.276 \pm 0.009$ | 36.39 | 0.00 |
| Diagram / Table PNG | $90.25 \pm 0.00$ | $90.25 \pm 0.00$ | $85.04 \pm 0.00$ | $85.04 \pm 0.00$ | $1.138 \pm 0.000$ | 20.00 | 0.00 |
| PowerPoint | $99.39 \pm 0.05$ | $72.35 \pm 1.55$ | $96.99 \pm 0.37$ | $-35.67 \pm 1.13$ | $0.104 \pm 0.000$ | 19.26 | 36.36 |
| Word Report | $99.95 \pm 0.01$ | $80.44 \pm 2.20$ | $99.67 \pm 0.08$ | $-18.06 \pm 1.59$ | $0.000 \pm 0.000$ | 23.03 | 36.95 |
| Excel Workbook | $99.28 \pm 0.11$ | $93.33 \pm 1.26$ | $84.39 \pm 0.59$ | $-42.85 \pm 0.54$ | $0.035 \pm 0.007$ | 58.00 | 45.61 |
| **Aggregate** | **99.79%** | **95.23%** | **95.95%** | **9.98%** | — | — | — |

Key quantitative findings from Tables 1 and 2:
1. **Pass Rates & Fallback Transparency:** Full MD and Oracle MCP achieved **3/3 (100%)** target recovery across every stratum (18/18 overall), with `used_full_fallback_in_oracle = false` in all 18 runs. Conversely, Non-Oracle MCP (even with IDF-stemmed `search_converted`) achieved **0/3 (0%)** direct hits across all strata, forcing full-document fallback in every case.
2. **Cold-Start vs. Steady-State VLM Latency:** For `Diagram / Table PNG` (`qwen3-vl:2b-instruct`), Trial 1 incurred **17.42 s** (model load cold start), whereas Trials 2 and 3 completed in **4.31 s** and **4.22 s** (mean $8.65 \pm 7.60\text{ s}$).
3. **Tokeniser Accuracy Gap:** `chars/4` severely undercounts punctuation-heavy formats—by **36.4%–45.6%** on raw Office XML and **58.0%** on Markdown-formatted Excel tables (`|` delimiters and numeric cells).

### 4.3 Illustrative Latency-Adjusted Cost (LAC)
Using Claude 3.5 Sonnet input pricing ($3.00 / MTok) and local RTX 3050 GPU power (70 W TDP at $0.12 / kWh, i.e., $2.33 \times 10^{-6}\text{ USD/s}$):
- **Long PDF (16–24 pages):** Naive Vision costs **$0.0401**/query; Realistic `pymupdf` costs **$0.0295**/query; Oracle MCP costs **$0.00023**/query ($174\times$ cheaper than Naive, $128\times$ cheaper than Realistic).
- **Diagram PNG (`local` VLM):** Naive Vision costs **$0.00317**/query; Local `qwen3-vl:2b-instruct` electricity for 8.65 s is **$0.000020** plus **$0.00031** for 103 MCP tokens—a **$9.6\times$** cost reduction with zero cloud image upload.

---

## 5. Discussion

### 5.1 Strawman vs. Realistic Baselines
Comparing against raw Office XML creates an artificial **99.95%** saving on Word documents ($326{,}913 \to 178$ tokens) because XML namespaces and style definitions never enter competent production pipelines. When evaluated against direct Python text extraction (`Realistic`), DocKit's *Full Markdown* mode actually introduces **+0.9% to +39.2% token overhead** (e.g., Markdown pipe tables in Excel expand $2{,}426 \to 3{,}378$ tokens). Thus, **DocKit Full MD is not a compression tool for native-text Office files**; its value on native-text files lies strictly in *selective MCP retrieval* (72.4%–99.2% savings under oracle queries) and unified format handling. By contrast, on **vision-gated documents** (scanned PDFs and diagrams), local OCR/VLM conversion delivers genuine **89.6%–93.2%** savings even in Full MD mode.

### 5.2 The Oracle Retrieval Confound
Our v2 ablation exposes the central vulnerability of lexical `search_converted`: even with IDF-stemmed term ranking, when an agent's query uses a domain synonym rather than an exact document keyword, direct hit rate drops from **100% to 0%**, and the fallback penalty makes Non-Oracle MCP **4.1%–42.9% more expensive** than direct text extraction on native-text files. While DocKit still saves **85.0%–90.3%** on scanned PDFs and PNGs even after a missed search, closing the oracle gap on long native-text documents requires augmenting `search_converted` with synonym expansion or lightweight dense embeddings (e.g., ColBERTv2 / MiniLM).

### 5.3 OCR Fidelity vs. Target Recovery
Although RapidOCR recovered the numeric target in 3/3 scanned PDFs, its overall WER was **0.276 ± 0.009** due to punctuation, spacing, and header distortions in rendered tables. Meanwhile, `qwen3-vl:2b-instruct` achieved **3/3** target recovery in ~4.3 s warm inference, but recorded **1.138 ± 0.000** WER because the simplified `AI_VISION_PROMPT` adds descriptive prose and formatting around the short 29-word table (insertions $I > N$). Binary "target-in-text" checks mask both surrounding OCR corruption and verbose VLM insertions that affect token budgets.

### 5.4 Threats to Validity and Limitations
1. **Synthetic Single-Domain Corpus:** All 18 documents were programmatically generated in English with clean ASCII/Arial rendering and petroleum-engineering terminology. Real-world corpora exhibit multi-column layouts, rotated/skewed scans, CJK/Arabic scripts, and cross-page tables.
2. **Sample Size ($n=3$):** While $n=3$ establishes variance across seeded templates, it falls short of the $n \ge 120$ per stratum required for $\pm 5\text{ pp}$ confidence intervals on heterogeneous real-world distributions.
3. **Tokenizer Scope:** We measured `cl100k_base` (GPT-4 family). Anthropic's proprietary BPE tokenizer and Llama-3 SentencePiece may shift exact token counts by $\pm 5\text{--}15\%$.
4. **Proxy End-Task Metric:** Target string recovery does not measure Information Preservation Rate (IPR) across all named entities or downstream QA accuracy with an LLM judge.

---

## 6. Conclusion and Future Work

Re-evaluating DocKit under exact `cl100k_base` tokenization, realistic direct-extraction baselines, `jiwer` WER, and oracle vs. non-oracle retrieval reveals a nuanced, scientifically grounded picture: **DocKit's primary token-saving mechanism is not Markdown stripping on Office files, but (1) replacing cloud vision tokens with local OCR/VLM on scanned PDFs and diagrams (89.6%–93.2% Full MD reduction; 90.3%–96.4% Oracle MCP reduction), and (2) selective MCP retrieval on long documents (72.4%–99.2% reduction when queries hit).**

Future work will execute the full $n=120$-per-stratum protocol across public benchmarks—**GovReport** (long native PDFs), **arXiv** (math/layout PDFs), **SEC EDGAR 10-K** (complex DOCX/PDF), **DocVQA / PFL-DocVQA** (noisy multi-page scans), and **ChartQA** (real charts)—with BCa bootstrap 95% confidence intervals, end-task QA accuracy (GPT-4o-mini / Claude Haiku), comparisons against **Nougat**, **Marker**, and **Docling**, and hybrid BM25/dense indexing inside `search_converted` to eliminate the lexical oracle confound.

---

## References

1. Anthropic. (2024). *Model Context Protocol (MCP) Specification*. https://modelcontextprotocol.io
2. Bai, J., et al. (2023). Qwen-VL: A Versatile Vision-Language Model for Understanding, Localization, Text Reading, and Beyond. *arXiv:2308.12966*.
3. Blecher, L., Cucurull, G., Scialom, T., & Stojnic, R. (2023). Nougat: Neural Optical Understanding for Academic Documents. *arXiv:2308.13418*.
4. Chen, H., et al. (2023). Walking Down the Memory Maze: Beyond Context Limit through Interactive Reading (MemWalker). *arXiv:2310.05029*.
5. Es, S., James, J., Espinosa-Anke, L., & Schockaert, S. (2023). RAGAS: Automated Evaluation of Retrieval Augmented Generation. *arXiv:2309.15217*.
6. Formal, T., Piwowarski, B., & Clinchant, S. (2021). SPLADE: Sparse Lexical and Expansion Model for First Stage Ranking. *SIGIR 2021*.
7. Jiang, H., Wu, Q., Lin, C.-Y., Yang, Y., & Qiu, L. (2023a). LLMLingua: Compressing Prompts for Accelerated Inference of Large Language Models. *EMNLP 2023*.
8. Jiang, H., Wu, Q., Luo, X., Li, D., Lin, C.-Y., Yang, Y., & Qiu, L. (2023b). LongLLMLingua: Accelerating and Enhancing LLMs in Long Context Scenarios via Prompt Compression. *ACL 2024* (*arXiv:2310.06839*).
9. Jiang, H., et al. (2024). LLMLingua-2: Data Distillation for Efficient and Faithful Task-Agnostic Prompt Compression. *ACL 2024*.
10. Kaplan, J., et al. (2020). Scaling Laws for Neural Language Models. *arXiv:2001.08361*.
11. Khattab, O., & Zaharia, M. (2020). ColBERT: Efficient and Effective Passage Search via Contextualized Late Interaction over BERT. *SIGIR 2020*.
12. Kim, G., et al. (2022). OCR-Free Document Understanding Transformer (Donut). *ECCV 2022*.
13. Kwon, W., et al. (2023). Efficient Memory Management for Large Language Model Serving with PagedAttention. *SOSP 2023*.
14. Lewis, P., et al. (2020). Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks. *NeurIPS 2020*.
15. Li, Y., et al. (2023). Compressing Context to Enhance Inference Efficiency of Large Language Models (Selective Context). *EMNLP 2023* (*arXiv:2304.01757*).
16. Liu, H., Li, C., Wu, Q., & Lee, Y. J. (2023a). Visual Instruction Tuning (LLaVA). *NeurIPS 2023*.
17. Liu, N. F., Lin, K., Hewitt, J., Paranjape, A., Bevilacqua, M., Petroni, F., & Liang, P. (2024). Lost in the Middle: How Language Models Use Long Contexts. *TACL 2024*.
18. Liu, Y., et al. (2023b). On the Hidden Mystery of OCR in Large Multimodal Models (OCRBench). *arXiv:2305.07895*.
19. Luccioni, A. S., Jernite, Y., & Strubell, E. (2023). Power Hungry Processing: Watts Driving the Cost of AI Deployment? *arXiv:2311.16863*.
20. Microsoft. (2024). *MarkItDown: Python tool for converting files and office documents to Markdown*. https://github.com/microsoft/markitdown
21. Nakano, R., et al. (2022). WebGPT: Browser-assisted question-answering with human feedback. *arXiv:2112.09332*.
22. Paruchuri, V. (2024). *Marker & Surya: Convert PDF to Markdown quickly with high accuracy*. https://github.com/VikParuchuri/marker
23. Reimers, N., & Gurevych, I. (2019). Sentence-BERT: Sentence Embeddings using Siamese BERT-Networks. *EMNLP 2019*.
24. Santhanam, K., Khattab, O., Saad-Falcon, J., Potts, C., & Zaharia, M. (2022). ColBERTv2: Effective and Efficient Retrieval via Lightweight Late Interaction. *NAACL 2022*.
25. Sarthi, P., et al. (2024). RAPTOR: Recursive Abstractive Processing for Tree-Organized Retrieval. *ICLR 2024*.
26. Schick, T., et al. (2023). Toolformer: Language Models Can Teach Themselves to Use Tools. *NeurIPS 2023*.
27. Thakur, N., Reimers, N., Rücklé, A., Srivastava, A., & Gurevych, I. (2021). BEIR: A Heterogeneous Benchmark for Zero-shot Evaluation of Information Retrieval Models. *NeurIPS Datasets & Benchmarks 2021*.
28. Wang, P., et al. (2024). Qwen2-VL: Enhancing Vision-Language Model's Perception of the World at Any Resolution. *arXiv:2409.12191*.
29. Xiao, G., Tian, Y., Chen, B., Han, S., & Lewis, M. (2024). Efficient Streaming Language Models with Attention Sinks (StreamingLLM). *ICLR 2024*.
30. Xu, F., Shi, W., & Choi, E. (2024). RECOMP: Improving Retrieval-Augmented LMs with Context Compression and Selective Augmentation. *ICLR 2024*.
31. Yao, S., et al. (2023). ReAct: Synergizing Reasoning and Acting in Language Models. *ICLR 2023*.
