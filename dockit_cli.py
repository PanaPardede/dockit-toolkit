"""DocKit from the command line: convert documents to Markdown files.

    python dockit_cli.py report.pdf slides.pptx [--out DIR] [--ocr offline|local|off]

Each result is saved as <out>/<filename>.md and only a short summary is printed,
so a caller (a person or an AI assistant) can read just the parts it needs.
Uses the same converter as the DocKit app, including offline OCR and local VLM.
"""

import argparse
import re
import sys
import tempfile
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

MAX_OUTLINE = 40
DEFAULT_LOCAL_URL = "http://localhost:11434/v1"
DEFAULT_LOCAL_MODEL = "qwen3-vl:2b-instruct"


def resolve_local_vlm_settings(
    vlm_url: str | None = None,
    vlm_model: str | None = None,
    full_page_pdf: bool = False,
) -> dict:
    """Build local AI Vision settings from settings.json (if local provider) or safe defaults."""
    from markitdown_gui import load_settings, provider_of, ai_endpoint

    saved = load_settings()
    prov, info = provider_of(saved)
    if not info["needs_key"]:
        url, default_model = ai_endpoint(saved)
        model = (saved.get("model") or "").strip() or default_model or DEFAULT_LOCAL_MODEL
    else:
        prov, url, model = "ollama", DEFAULT_LOCAL_URL, DEFAULT_LOCAL_MODEL
    return {
        "ai_vision_enabled": True,
        "provider": prov,
        "api_key": "",
        "base_url": (vlm_url or "").strip() or url or DEFAULT_LOCAL_URL,
        "model": (vlm_model or "").strip() or model,
        "compress_images": True,
        "pdf_full_page": bool(full_page_pdf),
    }


def convert_one(
    path: Path,
    out_dir: Path,
    ocr: str,
    vlm_url: str | None = None,
    vlm_model: str | None = None,
) -> str:
    from markitdown_gui import _find_cause, create_markitdown_instance, estimate_tokens, needs_ocr

    is_local = ocr in ("local", "local-full")
    settings = (
        resolve_local_vlm_settings(vlm_url, vlm_model, full_page_pdf=(ocr == "local-full"))
        if is_local
        else {"ocr_engine": ocr}
    )
    md, err, ai_used = create_markitdown_instance(settings)
    if md is None:
        raise RuntimeError(err)
    try:
        text = (md.convert(str(path)).markdown or "").strip()
    except Exception as exc:
        fatal = _find_cause(exc, "OCRFatalError") if ai_used else None
        if fatal is not None:
            raise RuntimeError(str(fatal)) from exc
        raise

    out = out_dir / f"{path.name}.md"
    out.write_text(text, encoding="utf-8")

    images_sent = sum(
        getattr(getattr(getattr(c, "converter", None), "ocr_service", None), "images_sent", 0)
        for c in getattr(md, "_converters", ())
    )
    used_ocr = (ocr in ("offline", "local", "local-full") and needs_ocr(path)) or (
        is_local and (images_sent > 0 or ocr == "local-full")
    )
    ocr_tag = ", Local VLM used" if (used_ocr and is_local) else (", OCR used" if used_ocr else "")
    lines = [f"{path.name}: {len(text):,} chars, ~{estimate_tokens(text):,} tokens{ocr_tag}", f"saved: {out}"]
    if not text:
        lines.append("warning: no text found" + ("" if ocr != "off" else " (try --ocr offline or --ocr local)"))
    headings = [(i + 1, l) for i, l in enumerate(text.splitlines()) if re.match(r"#{1,3} \S", l)]
    if headings:
        lines.append(f"outline (line: heading), first {min(len(headings), MAX_OUTLINE)} of {len(headings)}:")
        lines += [f"  {n}: {l}" for n, l in headings[:MAX_OUTLINE]]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "dockit-parse")
    ap.add_argument("--ocr", choices=["offline", "local", "local-full", "off"], default="offline",
                    help="offline = CPU OCR (default); local = hybrid VLM (figures + scanned pages); local-full = VLM on every PDF page")
    ap.add_argument("--vlm-url", default=None, help="Override local VLM OpenAI-compatible Base URL")
    ap.add_argument("--vlm-model", default=None, help="Override local VLM model name")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args.out.mkdir(parents=True, exist_ok=True)

    failed = 0
    for f in args.files:
        try:
            if not f.is_file():
                raise FileNotFoundError(f"not a file: {f}")
            print(convert_one(f, args.out, args.ocr, vlm_url=args.vlm_url, vlm_model=args.vlm_model))
        except Exception as e:
            failed += 1
            print(f"{f.name}: FAILED: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
