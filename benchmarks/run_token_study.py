"""Reproducible benchmark (v2) measuring token reduction, WER, and retrieval realism using DocKit.

Improvements over v1:
  1. True BPE tokenization via tiktoken (cl100k_base) alongside char/4 to measure Tokeniser Accuracy Gap (TAG).
  2. Word Error Rate (WER) via jiwer against known ground-truth text.
  3. Corrected PDF vision baseline (standard 72 dpi 595x842, removing v1's 2x pixel inflation) AND
     a realistic non-DocKit baseline (direct Python text extraction via pymupdf/python-docx/python-pptx/openpyxl).
  4. Oracle vs. Non-Oracle (lexically mismatched) search comparison, plus explicit tracking of the
     <=2,000-token full-read fallback in MCP selective mode.
  5. n=3 trials per document type with varied seeds, targets, positions, and lengths, reporting mean +/- std.

Run:
    python benchmarks/run_token_study.py
"""
from __future__ import annotations

import json
import math
import random
import re
import statistics
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import docx
import jiwer
import openpyxl
import pymupdf
import tiktoken
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation

import dockit_mcp
from markitdown_gui import estimate_tokens

ENC = tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    """Exact cl100k_base BPE token count."""
    if not text:
        return 0
    return len(ENC.encode(text, disallowed_special=()))


def _normalize_for_wer(text: str) -> str:
    """Strip Markdown formatting tokens and collapse whitespace for fair text-fidelity WER."""
    text = re.sub(r"[#*`|_=~>]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text


def compute_wer(reference: str, hypothesis: str) -> float:
    """Compute Word Error Rate between normalized ground-truth text and extracted Markdown."""
    ref = _normalize_for_wer(reference)
    hyp = _normalize_for_wer(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    return round(float(jiwer.wer(ref, hyp)), 4)


def _vision_tokens_anthropic(w: int, h: int) -> int:
    """Published Anthropic Claude Vision token formula: ceil(w*h/750) after longest-edge <= 1568px."""
    scale = min(1.0, 1568.0 / max(w, h))
    rw, rh = max(1, int(w * scale)), max(1, int(h * scale))
    return math.ceil((rw * rh) / 750.0)


def _raw_office_xml_tokens(path: Path) -> tuple[int, int]:
    """Return (cl100k_tokens, char4_tokens) of raw unzipped Office XML."""
    parts = []
    with zipfile.ZipFile(path, "r") as zf:
        for name in zf.namelist():
            if name.endswith((".xml", ".rels")):
                parts.append(zf.read(name).decode("utf-8", errors="ignore"))
    joined = "\n".join(parts)
    return count_tokens(joined), max(1, round(len(joined) / 4))


def _make_long_pdf(path: Path, seed: int) -> tuple[str, str, int, int, int, str, str]:
    """Multi-page native-text PDF with varied length, target, and position.

    Returns (target, ground_truth_text, pages, page_w, page_h, oracle_query, non_oracle_query).
    """
    rng = random.Random(100 + seed)
    n_pages = 16 + seed * 4  # 16, 20, 24 pages
    target_page = rng.randint(4, n_pages - 2)
    target_val = f"{3950 + seed * 435:,} BOPD"
    well_id = f"PN-{12 + seed * 3}"

    doc = pymupdf.open()
    gt_lines = []
    for i in range(1, n_pages + 1):
        page = doc.new_page(width=595, height=842)  # Standard A4 at 72 dpi
        n_paras = rng.randint(14, 18)
        lines = [f"Section {i}: Field Development & Reservoir Performance", "=" * 54, ""]
        for p in range(1, n_paras + 1):
            if i == target_page and p == n_paras // 2:
                sent = f"Key finding: Peak plateau oil rate for Well {well_id} is {target_val} at 38/64 in choke."
            else:
                sent = (
                    f"Paragraph {i}.{p}: Simulation run R-{i:02d} evaluates waterflood sweep efficiency, "
                    f"bottomhole pressure stability ({2800 + rng.randint(0, 400)} psi), and skin factor."
                )
            lines.append(sent)
        page_text = "\n".join(lines)
        page.insert_text((50, 50), page_text, fontsize=10)
        gt_lines.append(page_text)
    doc.save(path)
    doc.close()

    # Realistic non-DocKit baseline: direct PyMuPDF text extraction
    # Anthropic vision baseline: standard 72 dpi 595x842 (NOT 2x inflated)
    return (
        target_val,
        "\n".join(gt_lines),
        n_pages,
        595,
        842,
        well_id,
        "maximum daily hydrocarbon output plateau",
    )


def _extract_pdf_text_direct(path: Path) -> str:
    doc = pymupdf.open(path)
    text = "\n".join(page.get_text() for page in doc)
    doc.close()
    return text


def _render_report_image(path: Path, title: str, rows: list[tuple[str, str, str, str]]) -> tuple[int, int, str]:
    img = Image.new("RGB", (1100, 720), "white")
    d = ImageDraw.Draw(img)
    try:
        f_lg = ImageFont.truetype("arial.ttf", 28)
        f_md = ImageFont.truetype("arialbd.ttf", 18)
        f_sm = ImageFont.truetype("arial.ttf", 16)
    except Exception:
        f_lg = f_md = f_sm = ImageFont.load_default()
    d.text((40, 30), title, fill="black", font=f_lg)
    d.line([(40, 72), (1060, 72)], fill="black", width=2)
    d.rectangle([(40, 110), (1060, 390)], outline="black", width=2)
    d.line([(40, 155), (1060, 155)], fill="black", width=2)
    xs = [55, 340, 600, 840]
    for x in xs[1:]:
        d.line([(x - 15, 110), (x - 15, 390)], fill="black", width=1)
    headers = ["Parameter", "Measured", "Target", "Status"]
    for x, h in zip(xs, headers):
        d.text((x, 123), h, fill="black", font=f_md)
    for idx, r in enumerate(rows):
        y = 175 + idx * 50
        for x, val in zip(xs, r):
            d.text((x, y), val, fill="black", font=f_sm)
    img.save(path)

    gt = " ".join([title] + headers + [" ".join(r) for r in rows])
    return img.size[0], img.size[1], gt


def _make_scanned_pdf(path: Path, tmp_dir: Path, seed: int) -> tuple[str, str, int, int, int, str, str]:
    """Image-only scanned PDF (2-4 pages, no text layer)."""
    n_pages = 2 + seed  # 2, 3, 4 pages
    target_val = f"{1650 + seed * 295:,}"
    target_page = min(n_pages, 2)

    doc = pymupdf.open()
    gt_parts = []
    w, h = 1100, 720
    for idx in range(1, n_pages + 1):
        if idx == target_page:
            rows = [
                ("Oil Rate (BOPD)", target_val, "1,500", "PASS"),
                ("Water Cut (%)", f"{2.1 + seed * 0.8:.1f}", "< 5.0", "PASS"),
            ]
        else:
            rows = [
                ("Reservoir Pressure (psi)", f"{3050 + idx * 70:,}", "3,000", "PASS"),
                ("Gas-Oil Ratio (scf/stb)", f"{640 + idx * 35}", "700", "PASS"),
            ]
        img_p = tmp_dir / f"_scan_s{seed}_p{idx}.png"
        w, h, gt = _render_report_image(img_p, f"SCANNED LAB & WELL TEST - PAGE {idx}", rows)
        gt_parts.append(gt)
        page = doc.new_page(width=w, height=h)
        page.insert_image(page.rect, filename=str(img_p))
    doc.save(path)
    doc.close()
    return target_val, "\n".join(gt_parts), n_pages, w, h, "Oil Rate", "liquid flow throughput"


def _make_diagram_png(path: Path, seed: int) -> tuple[str, str, int, int, str, str]:
    """Chart/table PNG tested with ocr='local' (Ollama qwen3-vl:2b-instruct)."""
    target_val = f"{1280 + seed * 140:,}"
    well_name = f"WELL PN-0{seed + 2}"
    w, h, gt = _render_report_image(
        path,
        f"PETRANOVA FIELD - {well_name} TEST",
        [
            ("Oil Rate (BOPD)", target_val, "1,200", "PASS"),
            ("Gas Rate (MMSCFD)", f"{3.40 + seed * 0.45:.2f}", "3.20", "PASS"),
            ("Water Cut (%)", f"{1.8 + seed * 0.7:.1f}", "< 5.0", "PASS"),
        ],
    )
    return target_val, gt, w, h, "Oil Rate", "hydrocarbon production rate"


def _make_pptx(path: Path, seed: int) -> tuple[str, str, str, str, str]:
    """Multi-slide presentation with varied slide count and target."""
    rng = random.Random(200 + seed)
    n_slides = 10 + seed * 2  # 10, 12, 14 slides
    target_slide = rng.randint(3, n_slides - 1)
    target_val = f"{54.2 + seed * 8.2:.1f} MMSTB"

    prs = Presentation()
    gt_lines = []
    for i in range(1, n_slides + 1):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        title_txt = f"Slide {i}: Development Phase {i}"
        slide.shapes.title.text = title_txt
        gt_lines.append(title_txt)
        body = slide.placeholders[1].text_frame
        if i == target_slide:
            main_txt = f"Stochastic OOIP P50 estimate in Block {i} is {target_val}."
        else:
            main_txt = f"Overview of drilling schedule, surface facilities, and economics for stage {i}."
        body.text = main_txt
        gt_lines.append(main_txt)
        for b in range(4):
            p = body.add_paragraph()
            b_txt = f"Bullet {i}.{b + 1}: Detailed engineering assumption and sensitivity check."
            p.text = b_txt
            gt_lines.append(b_txt)
    prs.save(path)

    # Realistic baseline: direct python-pptx text extraction
    prs_r = Presentation(path)
    direct_lines = []
    for sl in prs_r.slides:
        for shape in sl.shapes:
            if shape.has_text_frame:
                direct_lines.append(shape.text_frame.text)
    return target_val, "\n".join(gt_lines), "\n".join(direct_lines), "OOIP", "in-place oil volume"


def _make_docx(path: Path, seed: int) -> tuple[str, str, str, str, str]:
    """Multi-section Word report with varied sections and target."""
    rng = random.Random(300 + seed)
    n_sections = 6 + seed * 2  # 6, 8, 10 sections
    target_sec = rng.randint(2, n_sections - 1)
    target_val = f"{15.4 + seed * 3.3:.1f}%"

    d = docx.Document()
    title = f"Annual Field Review - Cycle {seed + 1}"
    d.add_heading(title, level=0)
    gt_lines = [title]
    for i in range(1, n_sections + 1):
        sec_h = f"Section {i}: Technical Evaluation"
        d.add_heading(sec_h, level=1)
        gt_lines.append(sec_h)
        for p in range(6):
            if i == target_sec and p == 3:
                txt = f"Incremental recovery factor from waterflooding is {target_val} over 15 years."
            else:
                txt = f"Narrative {i}.{p}: Pressure transient analysis and material balance confirm aquifer support."
            d.add_paragraph(txt)
            gt_lines.append(txt)
    d.save(path)

    # Realistic baseline: direct python-docx text extraction
    d_r = docx.Document(path)
    direct_text = "\n".join(p.text for p in d_r.paragraphs if p.text.strip())
    return target_val, "\n".join(gt_lines), direct_text, "recovery factor", "sweep efficiency percentage"


def _make_xlsx(path: Path, seed: int) -> tuple[str, str, str, str, str]:
    """3-sheet Excel workbook with varied row counts and target."""
    n_years = 40 + seed * 10  # 40, 50, 60 rows per sheet -> 120, 150, 180 rows
    target_year = 2030 + seed * 5
    target_val = f"{380.5 + seed * 32.0:.1f}"

    wb = openpyxl.Workbook()
    gt_lines = []
    for s_idx in range(1, 4):
        ws = wb.active if s_idx == 1 else wb.create_sheet(f"Scenario_{s_idx}")
        if s_idx == 1:
            ws.title = "Scenario_1"
        header = ["Year", "Oil_BOPD", "Gas_MMSCFD", "Water_BWPD", "NPV_MUSD"]
        ws.append(header)
        gt_lines.append(f"Scenario_{s_idx} " + " ".join(header))
        for yr in range(2026, 2026 + n_years):
            npv = target_val if (s_idx == 2 and yr == target_year) else f"{100 + s_idx * 10 + (yr - 2026) * 0.5:.1f}"
            row = [yr, 1500 - (yr - 2026) * 15, 4.2, 120 + (yr - 2026) * 8, npv]
            ws.append(row)
            gt_lines.append(" ".join(str(x) for x in row))
    wb.save(path)

    # Realistic baseline: direct openpyxl cell extraction
    wb_r = openpyxl.load_workbook(path, data_only=True)
    direct_lines = []
    for name in wb_r.sheetnames:
        ws = wb_r[name]
        direct_lines.append(name)
        for row in ws.iter_rows(values_only=True):
            direct_lines.append("\t".join(str(c) for c in row if c is not None))
    return target_val, "\n".join(gt_lines), "\n".join(direct_lines), str(target_year), "net present value forecast"


def run_trial(seed: int, tmp_dir: Path) -> list[dict]:
    """Execute one full trial across all 6 document types."""
    cases = []

    p_pdf = tmp_dir / f"long_report_s{seed}.pdf"
    t_pdf, gt_pdf, pages_pdf, pw, ph, q_pdf, nq_pdf = _make_long_pdf(p_pdf, seed)
    direct_pdf_txt = _extract_pdf_text_direct(p_pdf)
    cases.append((
        "Long PDF (16-24 pages)",
        p_pdf, "offline", t_pdf, gt_pdf,
        pages_pdf * _vision_tokens_anthropic(pw, ph),
        pages_pdf * _vision_tokens_anthropic(pw, ph),  # char4 not applicable to vision
        count_tokens(direct_pdf_txt),
        q_pdf, nq_pdf,
    ))

    p_scan = tmp_dir / f"scanned_s{seed}.pdf"
    t_scan, gt_scan, pages_scan, sw, sh, q_scan, nq_scan = _make_scanned_pdf(p_scan, tmp_dir, seed)
    scan_vis = pages_scan * _vision_tokens_anthropic(sw, sh)
    cases.append((
        "Scanned PDF (2-4 pages, no text)",
        p_scan, "offline", t_scan, gt_scan,
        scan_vis, scan_vis, scan_vis,  # no text layer: realistic non-DocKit still needs Vision
        q_scan, nq_scan,
    ))

    p_img = tmp_dir / f"well_test_s{seed}.png"
    t_img, gt_img, iw, ih, q_img, nq_img = _make_diagram_png(p_img, seed)
    img_vis = _vision_tokens_anthropic(iw, ih)
    cases.append((
        "Diagram / Table PNG (local VLM)",
        p_img, "local", t_img, gt_img,
        img_vis, img_vis, img_vis,
        q_img, nq_img,
    ))

    p_pptx = tmp_dir / f"deck_s{seed}.pptx"
    t_pptx, gt_pptx, direct_pptx, q_pptx, nq_pptx = _make_pptx(p_pptx, seed)
    xml_cl100k_pptx, xml_char4_pptx = _raw_office_xml_tokens(p_pptx)
    cases.append((
        "PowerPoint (10-14 slides)",
        p_pptx, "off", t_pptx, gt_pptx,
        xml_cl100k_pptx, xml_char4_pptx, count_tokens(direct_pptx),
        q_pptx, nq_pptx,
    ))

    p_docx = tmp_dir / f"field_review_s{seed}.docx"
    t_docx, gt_docx, direct_docx, q_docx, nq_docx = _make_docx(p_docx, seed)
    xml_cl100k_docx, xml_char4_docx = _raw_office_xml_tokens(p_docx)
    cases.append((
        "Word Report (6-10 sections)",
        p_docx, "off", t_docx, gt_docx,
        xml_cl100k_docx, xml_char4_docx, count_tokens(direct_docx),
        q_docx, nq_docx,
    ))

    p_xlsx = tmp_dir / f"economics_s{seed}.xlsx"
    t_xlsx, gt_xlsx, direct_xlsx, q_xlsx, nq_xlsx = _make_xlsx(p_xlsx, seed)
    xml_cl100k_xlsx, xml_char4_xlsx = _raw_office_xml_tokens(p_xlsx)
    cases.append((
        "Excel Workbook (3 sheets, 120-180 rows)",
        p_xlsx, "off", t_xlsx, gt_xlsx,
        xml_cl100k_xlsx, xml_char4_xlsx, count_tokens(direct_xlsx),
        q_xlsx, nq_xlsx,
    ))

    trial_results = []
    for (
        label, path, ocr, target, gt_text,
        naive_cl100k, naive_char4, realistic_cl100k,
        oracle_q, non_oracle_q,
    ) in cases:
        t0 = time.perf_counter()
        mcp_summary_str = dockit_mcp.convert_document(str(path), ocr=ocr)
        elapsed = time.perf_counter() - t0

        saved_line = next(l for l in mcp_summary_str.splitlines() if l.startswith("saved: "))
        md_path = Path(saved_line.split("saved: ", 1)[1].strip())
        md_text = md_path.read_text(encoding="utf-8", errors="replace")

        full_cl100k = count_tokens(md_text)
        full_char4 = estimate_tokens(md_text)
        summary_cl100k = count_tokens(mcp_summary_str)

        # Tokeniser Accuracy Gap (TAG) on Full MD
        tag_full_pct = round(abs(full_char4 - full_cl100k) / max(1, full_cl100k) * 100.0, 2)
        tag_naive_pct = round(abs(naive_char4 - naive_cl100k) / max(1, naive_cl100k) * 100.0, 2)

        # WER
        wer = compute_wer(gt_text, md_text)

        # Oracle MCP Selective workflow
        oracle_res = dockit_mcp.search_converted(str(md_path), oracle_q, max_hits=3)
        oracle_search_tokens = summary_cl100k + count_tokens(oracle_res)
        used_full_fallback = False
        if full_cl100k <= 2000 and full_cl100k < count_tokens(oracle_res):
            oracle_selective_tokens = summary_cl100k + full_cl100k
            used_full_fallback = True
        else:
            oracle_selective_tokens = oracle_search_tokens

        oracle_hit = (target in md_text) and (
            (target in oracle_res) or used_full_fallback
        )

        # Non-Oracle MCP Selective workflow (realistic lexical miss -> fallback full read)
        non_oracle_res = dockit_mcp.search_converted(str(md_path), non_oracle_q, max_hits=3)
        non_oracle_direct_hit = target in non_oracle_res
        if non_oracle_direct_hit:
            non_oracle_tokens = summary_cl100k + count_tokens(non_oracle_res)
        else:
            # Lexical miss: agent paid for summary + failed search, then falls back to full read
            non_oracle_tokens = summary_cl100k + count_tokens(non_oracle_res) + full_cl100k

        red_full_vs_naive = (1.0 - full_cl100k / naive_cl100k) * 100.0
        red_oracle_vs_naive = (1.0 - oracle_selective_tokens / naive_cl100k) * 100.0
        red_non_oracle_vs_naive = (1.0 - non_oracle_tokens / naive_cl100k) * 100.0
        red_oracle_vs_realistic = (1.0 - oracle_selective_tokens / realistic_cl100k) * 100.0
        red_non_oracle_vs_realistic = (1.0 - non_oracle_tokens / realistic_cl100k) * 100.0

        trial_results.append({
            "trial": seed + 1,
            "document": label,
            "ocr_mode": ocr,
            "file_bytes": path.stat().st_size,
            "naive_tokens_cl100k": naive_cl100k,
            "naive_tokens_char4": naive_char4,
            "realistic_baseline_tokens": realistic_cl100k,
            "full_md_tokens_cl100k": full_cl100k,
            "full_md_tokens_char4": full_char4,
            "mcp_oracle_tokens": oracle_selective_tokens,
            "mcp_non_oracle_tokens": non_oracle_tokens,
            "used_full_fallback_in_oracle": used_full_fallback,
            "tag_full_md_pct": tag_full_pct,
            "tag_naive_pct": tag_naive_pct,
            "wer": wer,
            "reduction_full_vs_naive_pct": round(red_full_vs_naive, 2),
            "reduction_oracle_vs_naive_pct": round(red_oracle_vs_naive, 2),
            "reduction_non_oracle_vs_naive_pct": round(red_non_oracle_vs_naive, 2),
            "reduction_oracle_vs_realistic_pct": round(red_oracle_vs_realistic, 2),
            "reduction_non_oracle_vs_realistic_pct": round(red_non_oracle_vs_realistic, 2),
            "local_time_s": round(elapsed, 2),
            "target_in_full_md": target in md_text,
            "oracle_hit": oracle_hit,
            "non_oracle_direct_hit": non_oracle_direct_hit,
        })
    return trial_results


def _mean_std(vals: list[float]) -> tuple[float, float]:
    m = statistics.mean(vals)
    s = statistics.stdev(vals) if len(vals) > 1 else 0.0
    return round(m, 2), round(s, 2)


def main() -> None:
    n_trials = 3
    all_trials: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="dockit_bench_v2_") as tmp:
        tmp_dir = Path(tmp)
        for seed in range(n_trials):
            print(f"Running trial {seed + 1}/{n_trials}...")
            all_trials.extend(run_trial(seed, tmp_dir))

    # Aggregate per document type
    doc_order = []
    for r in all_trials:
        if r["document"] not in doc_order:
            doc_order.append(r["document"])

    summary = []
    for doc_name in doc_order:
        rows = [r for r in all_trials if r["document"] == doc_name]
        naive_m, naive_s = _mean_std([r["naive_tokens_cl100k"] for r in rows])
        real_m, real_s = _mean_std([r["realistic_baseline_tokens"] for r in rows])
        full_m, full_s = _mean_std([r["full_md_tokens_cl100k"] for r in rows])
        ora_m, ora_s = _mean_std([r["mcp_oracle_tokens"] for r in rows])
        nora_m, nora_s = _mean_std([r["mcp_non_oracle_tokens"] for r in rows])
        wer_m, wer_s = _mean_std([r["wer"] for r in rows])
        time_m, time_s = _mean_std([r["local_time_s"] for r in rows])
        red_ora_naive_m, red_ora_naive_s = _mean_std([r["reduction_oracle_vs_naive_pct"] for r in rows])
        red_nora_naive_m, red_nora_naive_s = _mean_std([r["reduction_non_oracle_vs_naive_pct"] for r in rows])
        red_ora_real_m, red_ora_real_s = _mean_std([r["reduction_oracle_vs_realistic_pct"] for r in rows])
        red_nora_real_m, red_nora_real_s = _mean_std([r["reduction_non_oracle_vs_realistic_pct"] for r in rows])
        tag_full_m, _ = _mean_std([r["tag_full_md_pct"] for r in rows])
        tag_naive_m, _ = _mean_std([r["tag_naive_pct"] for r in rows])

        summary.append({
            "document": doc_name,
            "ocr_mode": rows[0]["ocr_mode"],
            "n_trials": len(rows),
            "naive_tokens_mean": naive_m,
            "naive_tokens_std": naive_s,
            "realistic_tokens_mean": real_m,
            "realistic_tokens_std": real_s,
            "full_md_tokens_mean": full_m,
            "full_md_tokens_std": full_s,
            "mcp_oracle_tokens_mean": ora_m,
            "mcp_oracle_tokens_std": ora_s,
            "mcp_non_oracle_tokens_mean": nora_m,
            "mcp_non_oracle_tokens_std": nora_s,
            "wer_mean": round(statistics.mean([r["wer"] for r in rows]), 4),
            "wer_std": round(statistics.stdev([r["wer"] for r in rows]), 4),
            "tag_full_md_pct_mean": tag_full_m,
            "tag_naive_pct_mean": tag_naive_m,
            "reduction_oracle_vs_naive_mean": red_ora_naive_m,
            "reduction_oracle_vs_naive_std": red_ora_naive_s,
            "reduction_non_oracle_vs_naive_mean": red_nora_naive_m,
            "reduction_non_oracle_vs_naive_std": red_nora_naive_s,
            "reduction_oracle_vs_realistic_mean": red_ora_real_m,
            "reduction_oracle_vs_realistic_std": red_ora_real_s,
            "reduction_non_oracle_vs_realistic_mean": red_nora_real_m,
            "reduction_non_oracle_vs_realistic_std": red_nora_real_s,
            "local_time_s_mean": time_m,
            "local_time_s_std": time_s,
            "oracle_pass_rate": f"{sum(1 for r in rows if r['oracle_hit'])}/{len(rows)}",
            "non_oracle_direct_hit_rate": f"{sum(1 for r in rows if r['non_oracle_direct_hit'])}/{len(rows)}",
            "full_md_pass_rate": f"{sum(1 for r in rows if r['target_in_full_md'])}/{len(rows)}",
        })

    payload = {
        "benchmark_version": "2.0",
        "tokenizer": "cl100k_base",
        "n_trials_per_type": n_trials,
        "summary": summary,
        "trials": all_trials,
    }
    out_json = ROOT / "benchmarks" / "results_v2.json"
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"\nSaved v2 results to {out_json}")

    print("\n| Document | OCR | Naive (cl100k) | Realistic (cl100k) | Full MD | Oracle MCP | Non-Oracle MCP | WER | Time (s) |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for s in summary:
        print(
            f"| {s['document']} | `{s['ocr_mode']}` | "
            f"{s['naive_tokens_mean']:.0f} ± {s['naive_tokens_std']:.0f} | "
            f"{s['realistic_tokens_mean']:.0f} ± {s['realistic_tokens_std']:.0f} | "
            f"{s['full_md_tokens_mean']:.0f} ± {s['full_md_tokens_std']:.0f} | "
            f"{s['mcp_oracle_tokens_mean']:.0f} ± {s['mcp_oracle_tokens_std']:.0f} | "
            f"{s['mcp_non_oracle_tokens_mean']:.0f} ± {s['mcp_non_oracle_tokens_std']:.0f} | "
            f"{s['wer_mean']:.3f} ± {s['wer_std']:.3f} | "
            f"{s['local_time_s_mean']:.2f} ± {s['local_time_s_std']:.2f} |"
        )


if __name__ == "__main__":
    main()
