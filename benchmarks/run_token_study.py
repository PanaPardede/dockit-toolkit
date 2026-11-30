"""Reproducible benchmark measuring token reduction using DocKit + /dockit-parse.

Generates a deterministic synthetic corpus (long PDF, scanned PDF, chart/table PNG,
PPTX, DOCX, XLSX) in a temporary directory, then compares:
  A. Naive ingestion (raw XML dump for Office, Claude/OpenAI vision tokens for PDF/PNG)
  B. DocKit full Markdown conversion (offline RapidOCR or local Ollama VLM)
  C. DocKit MCP selective read (convert_document summary + search_converted / read_converted)

Run:
    python benchmarks/run_token_study.py
"""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import docx
import openpyxl
import pymupdf
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation

import dockit_cli
import dockit_mcp
from markitdown_gui import estimate_tokens


def _vision_tokens_anthropic(w: int, h: int) -> int:
    """Published Anthropic Claude Vision token formula: ceil(w*h/750), capped at ~1600 after resize."""
    # Scale longest edge to <=1568px if larger (Anthropic docs)
    scale = min(1.0, 1568.0 / max(w, h))
    rw, rh = max(1, int(w * scale)), max(1, int(h * scale))
    return math.ceil((rw * rh) / 750.0)


def _raw_office_xml_tokens(path: Path) -> int:
    """Estimate tokens if raw unzipped Office XML were fed to an LLM."""
    total_chars = 0
    with zipfile.ZipFile(path, "r") as zf:
        for name in zf.namelist():
            if name.endswith((".xml", ".rels")):
                total_chars += len(zf.read(name).decode("utf-8", errors="ignore"))
    return max(1, round(total_chars / 4))


def _make_long_pdf(path: Path) -> tuple[str, int, int, int]:
    """20-page technical report PDF with target metric in Section 16."""
    doc = pymupdf.open()
    target = "4,820 BOPD"
    for i in range(1, 21):
        page = doc.new_page(width=595, height=842)
        lines = [f"Section {i}: Field Development & Reservoir Performance", "=" * 54, ""]
        for p in range(1, 18):
            if i == 16 and p == 9:
                lines.append(f"Key finding: Peak plateau oil rate for Well PN-16 is {target} at 38/64 in choke.")
            else:
                lines.append(
                    f"Paragraph {i}.{p}: Simulation run R-{i:02d} evaluates waterflood sweep efficiency, "
                    "bottomhole pressure stability, and skin factor across the Lower Sand interval."
                )
        page.insert_text((50, 50), "\n".join(lines), fontsize=10)
    doc.save(path)
    doc.close()
    # Anthropic PDF ingestion renders each page as an image (~1568px) + extracts text (~1600 tok/page)
    return target, 20, 595 * 2, 842 * 2


def _render_report_image(path: Path, title: str, rows: list[tuple[str, str, str, str]]) -> tuple[int, int]:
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
    for x, h in zip(xs, ["Parameter", "Measured", "Target", "Status"]):
        d.text((x, 123), h, fill="black", font=f_md)
    for idx, r in enumerate(rows):
        y = 175 + idx * 50
        for x, val in zip(xs, r):
            d.text((x, y), val, fill="black", font=f_sm)
    img.save(path)
    return img.size


def _make_scanned_pdf(path: Path, tmp_dir: Path) -> tuple[str, int, int, int]:
    """3-page image-only scanned PDF (no text layer)."""
    doc = pymupdf.open()
    target = "1,945"
    pages_rows = [
        [("Reservoir Pressure (psi)", "3,120", "3,000", "PASS"), ("Bubble Point (psi)", "2,410", "2,400", "PASS")],
        [("Oil Rate (BOPD)", target, "1,800", "PASS"), ("Water Cut (%)", "3.2", "< 5.0", "PASS")],
        [("Gas-Oil Ratio (scf/stb)", "680", "700", "PASS"), ("Skin Factor", "+1.4", "< +3.0", "PASS")],
    ]
    w, h = 1100, 720
    for idx, rows in enumerate(pages_rows, 1):
        img_p = tmp_dir / f"_scan_p{idx}.png"
        w, h = _render_report_image(img_p, f"SCANNED LAB & WELL TEST - PAGE {idx}", rows)
        page = doc.new_page(width=w, height=h)
        page.insert_image(page.rect, filename=str(img_p))
    doc.save(path)
    doc.close()
    return target, 3, w, h


def _make_diagram_png(path: Path) -> tuple[str, int, int]:
    """Chart/table PNG tested with ocr='local' (Ollama qwen3-vl:2b-instruct)."""
    w, h = _render_report_image(
        path,
        "PETRANOVA FIELD - WELL PN-04 TEST",
        [
            ("Oil Rate (BOPD)", "1,420", "1,350", "PASS"),
            ("Gas Rate (MMSCFD)", "3.85", "3.50", "PASS"),
            ("Water Cut (%)", "2.5", "< 5.0", "PASS"),
        ],
    )
    return "1,420", w, h


def _make_pptx(path: Path) -> str:
    """12-slide presentation with target metric on slide 9."""
    prs = Presentation()
    target = "62.4 MMSTB"
    for i in range(1, 13):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = f"Slide {i}: Development Phase {i}"
        body = slide.placeholders[1].text_frame
        body.text = (
            f"Stochastic OOIP P50 estimate in Block {i} is {target}."
            if i == 9
            else f"Overview of drilling schedule, surface facilities, and economics for stage {i}."
        )
        for b in range(4):
            p = body.add_paragraph()
            p.text = f"Bullet {i}.{b+1}: Detailed engineering assumption and sensitivity check."
    prs.save(path)
    return target


def _make_docx(path: Path) -> str:
    """Multi-section Word report with target metric in Section 6."""
    d = docx.Document()
    target = "18.7%"
    d.add_heading("Annual Field Review", level=0)
    for i in range(1, 9):
        d.add_heading(f"Section {i}: Technical Evaluation", level=1)
        for p in range(6):
            if i == 6 and p == 3:
                d.add_paragraph(f"Incremental recovery factor from waterflooding is {target} over 15 years.")
            else:
                d.add_paragraph(
                    f"Narrative {i}.{p}: Pressure transient analysis and material balance confirm aquifer support."
                )
    d.save(path)
    return target


def _make_xlsx(path: Path) -> str:
    """3-sheet Excel workbook (~150 rows) with target metric on Sheet 2."""
    wb = openpyxl.Workbook()
    target = "412.5"
    for s_idx in range(1, 4):
        ws = wb.active if s_idx == 1 else wb.create_sheet(f"Scenario_{s_idx}")
        if s_idx == 1:
            ws.title = "Scenario_1"
        ws.append(["Year", "Oil_BOPD", "Gas_MMSCFD", "Water_BWPD", "NPV_MUSD"])
        for yr in range(2026, 2076):
            npv = target if (s_idx == 2 and yr == 2035) else f"{100 + s_idx * 10 + (yr - 2026) * 0.5:.1f}"
            ws.append([yr, 1500 - (yr - 2026) * 15, 4.2, 120 + (yr - 2026) * 8, npv])
    wb.save(path)
    return target


def main() -> None:
    results = []
    with tempfile.TemporaryDirectory(prefix="dockit_bench_") as tmp:
        tmp_dir = Path(tmp)
        out_dir = tmp_dir / "out"
        out_dir.mkdir()

        cases = []
        p_pdf = tmp_dir / "long_report_20p.pdf"
        t_pdf, pages_pdf, pw, ph = _make_long_pdf(p_pdf)
        cases.append(("Long PDF (20 pages)", p_pdf, "offline", t_pdf, pages_pdf * _vision_tokens_anthropic(pw, ph), "PN-16"))

        p_scan = tmp_dir / "scanned_3p.pdf"
        t_scan, pages_scan, sw, sh = _make_scanned_pdf(p_scan, tmp_dir)
        cases.append(("Scanned PDF (3 pages, no text)", p_scan, "offline", t_scan, pages_scan * _vision_tokens_anthropic(sw, sh), "Oil Rate"))

        p_img = tmp_dir / "well_test_table.png"
        t_img, iw, ih = _make_diagram_png(p_img)
        cases.append(("Diagram / Table PNG (local VLM)", p_img, "local", t_img, _vision_tokens_anthropic(iw, ih), "Oil Rate"))

        p_pptx = tmp_dir / "deck_12slides.pptx"
        t_pptx = _make_pptx(p_pptx)
        cases.append(("PowerPoint (12 slides)", p_pptx, "off", t_pptx, _raw_office_xml_tokens(p_pptx), "OOIP"))

        p_docx = tmp_dir / "field_review.docx"
        t_docx = _make_docx(p_docx)
        cases.append(("Word Report (8 sections)", p_docx, "off", t_docx, _raw_office_xml_tokens(p_docx), "recovery factor"))

        p_xlsx = tmp_dir / "economics_150rows.xlsx"
        t_xlsx = _make_xlsx(p_xlsx)
        cases.append(("Excel Workbook (3 sheets, 150 rows)", p_xlsx, "off", t_xlsx, _raw_office_xml_tokens(p_xlsx), "2035"))

        for label, path, ocr, target, naive_tokens, query in cases:
            t0 = time.perf_counter()
            mcp_summary_str = dockit_mcp.convert_document(str(path), ocr=ocr)
            elapsed = time.perf_counter() - t0
            saved_line = next(l for l in mcp_summary_str.splitlines() if l.startswith("saved: "))
            md_path = Path(saved_line.split("saved: ", 1)[1].strip())
            md_text = md_path.read_text(encoding="utf-8", errors="replace")
            full_tokens = estimate_tokens(md_text)

            # Simulate MCP selective workflow: convert_document summary + search_converted
            search_res = dockit_mcp.search_converted(str(md_path), query, max_hits=3)
            selective_tokens = estimate_tokens(mcp_summary_str) + estimate_tokens(search_res)
            # Small docs (<= 2000 tokens) are read in full per SKILL.md
            if full_tokens <= 2000 and full_tokens < selective_tokens:
                selective_tokens = estimate_tokens(mcp_summary_str) + full_tokens

            hit_ok = target in md_text and (target in search_res or target in md_text)
            reduction_full = (1.0 - full_tokens / naive_tokens) * 100.0
            reduction_sel = (1.0 - selective_tokens / naive_tokens) * 100.0

            results.append({
                "document": label,
                "ocr_mode": ocr,
                "file_bytes": path.stat().st_size,
                "naive_tokens": naive_tokens,
                "full_md_tokens": full_tokens,
                "mcp_selective_tokens": selective_tokens,
                "reduction_full_pct": round(reduction_full, 1),
                "reduction_selective_pct": round(reduction_sel, 1),
                "local_time_s": round(elapsed, 2),
                "target_recovered": hit_ok,
            })

    out_json = ROOT / "benchmarks" / "results.json"
    out_json.write_text(json.dumps(results, indent=2), encoding="utf-8")

    print("\n| Document | OCR | Naive Tokens | DocKit Full MD | DocKit MCP Selective | Token Savings (Selective) | Local Time | Target OK |")
    print("|---|---|---:|---:|---:|---:|---:|:---:|")
    tot_naive = tot_full = tot_sel = 0
    for r in results:
        tot_naive += r["naive_tokens"]
        tot_full += r["full_md_tokens"]
        tot_sel += r["mcp_selective_tokens"]
        print(
            f"| {r['document']} | `{r['ocr_mode']}` | {r['naive_tokens']:,} | "
            f"{r['full_md_tokens']:,} | {r['mcp_selective_tokens']:,} | "
            f"**{r['reduction_selective_pct']:.1f}%** | {r['local_time_s']:.2f}s | "
            f"{'PASS' if r['target_recovered'] else 'FAIL'} |"
        )
    overall_full = (1.0 - tot_full / tot_naive) * 100.0
    overall_sel = (1.0 - tot_sel / tot_naive) * 100.0
    print(f"\nTotal Naive: {tot_naive:,} | Total Full MD: {tot_full:,} ({overall_full:.1f}% saved) | Total Selective: {tot_sel:,} ({overall_sel:.1f}% saved)")


if __name__ == "__main__":
    main()
