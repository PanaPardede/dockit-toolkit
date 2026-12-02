"""
Enhanced PDF Converter with OCR support for embedded images.
Extracts images from PDFs and performs OCR while maintaining document context.
"""

import io
import sys
from typing import Any, BinaryIO, Optional

from markitdown import DocumentConverter, DocumentConverterResult, StreamInfo
from markitdown._exceptions import (
    MissingDependencyException,
    MISSING_DEPENDENCY_MESSAGE,
)
from ._ocr_service import (
    LLMVisionOCRService,
    OCRFatalError,
    analyze_embedded_image,
    should_skip_image,
)

# Import dependencies
_dependency_exc_info = None
try:
    import pdfminer
    import pdfminer.high_level
    import pdfplumber
    from PIL import Image
except ImportError:
    _dependency_exc_info = sys.exc_info()


def _raw_page_images(page: Any) -> list[Any]:
    """Return raw pdfplumber image descriptors on `page` without decoding/rendering them."""
    if hasattr(page, "images") and page.images:
        return list(page.images)
    if hasattr(page, "objects"):
        if "image" in page.objects and page.objects["image"]:
            return list(page.objects["image"])
        for obj_type, objs in page.objects.items():
            if ("image" in obj_type.lower() or "xobject" in obj_type.lower()) and objs:
                return list(objs)
    return []


def _bbox_is_skippable(img_dict: dict) -> bool:
    """Fast O(1) geometry check matching should_skip_image() at 150 DPI before rendering."""
    x0, y0 = img_dict.get("x0", 0), img_dict.get("top", 0)
    x1, y1 = img_dict.get("x1", 0), img_dict.get("bottom", 0)
    if x1 <= x0 or y1 <= y0:
        return False
    w_px = (x1 - x0) * (150.0 / 72.0)
    h_px = (y1 - y0) * (150.0 / 72.0)
    if w_px < 80 or h_px < 80:
        return True
    return max(w_px / h_px, h_px / w_px) > 15.0


def _ocr_rendered_page(page: Any, ocr_service: Any) -> str:
    """Render a pdfplumber `page` at 200 DPI and run `ocr_service`, returning a formatted OCR block or ''."""
    # Render at 200 DPI: clearly better OCR than 150 on small print, ~15% slower
    page_img = page.to_image(resolution=200)
    img_stream = io.BytesIO()
    page_img.original.save(img_stream, format="PNG")
    img_stream.seek(0)
    ocr_text = ocr_service.extract_text(img_stream).text.strip()
    return f"*[Image OCR]\n{ocr_text}\n[End OCR]*" if ocr_text else ""


def _extract_lines_with_y(page: Any, raw_text: str, use_words: bool = False) -> list[dict]:
    """Group page text into Y-ordered lines; word-based upright grouping avoids vertical char artifacts."""
    if use_words and hasattr(page, "extract_words"):
        try:
            words = page.extract_words(extra_attrs=["upright"])
        except TypeError:
            words = page.extract_words()
        upright = [w for w in (words or []) if w.get("upright", True) and str(w.get("text", "")).strip()]
        if upright:
            lines: list[dict] = []
            cur_words: list[str] = []
            cur_y: float | None = None
            for w in sorted(upright, key=lambda item: (item["top"], item["x0"])):
                y = float(w["top"])
                if cur_y is None:
                    cur_y = y
                elif abs(y - cur_y) > 3.0:
                    lines.append({"y": cur_y, "text": " ".join(cur_words)})
                    cur_words = []
                    cur_y = y
                cur_words.append(str(w["text"]).strip())
            if cur_words:
                lines.append({"y": cur_y, "text": " ".join(cur_words)})
            return lines

    chars = getattr(page, "chars", None)
    if chars:
        lines = []
        current_line = []
        current_y = None
        for char in sorted(chars, key=lambda c: (c["top"], c["x0"])):
            y = char["top"]
            if current_y is None:
                current_y = y
            elif abs(y - current_y) > 2:
                if current_line:
                    lines.append({"y": current_y, "text": "".join(c["text"] for c in current_line).strip()})
                current_line = []
                current_y = y
            current_line.append(char)
        if current_line:
            lines.append({"y": current_y, "text": "".join(c["text"] for c in current_line).strip()})
        return lines

    return [{"y": i * 10, "text": line} for i, line in enumerate(raw_text.split("\n"))]


def _nearby_text_context(
    lines_with_y: list[dict], y_top: float, y_bottom: float | None = None, window: float = 95.0
) -> str:
    """Collect text lines closest to `[y_top, y_bottom]` so figure prompts carry nearby captions/headings."""
    bottom = y_top if y_bottom is None else max(y_top, y_bottom)

    def _dist(y: float) -> float:
        return 0.0 if y_top <= y <= bottom else min(abs(y - y_top), abs(y - bottom))

    ranked = sorted(
        (item for item in lines_with_y if item["text"]),
        key=lambda item: _dist(item["y"]),
    )
    near = [item["text"] for item in ranked if _dist(item["y"]) <= window] or [item["text"] for item in ranked[:3]]
    return " ".join(near)[:280]


def _extract_images_from_page(page: Any) -> list[dict]:
    """
    Extract images from a PDF page by rendering page regions.

    Returns:
        List of dicts with 'stream', 'bbox', 'name', 'y_pos' keys
    """
    images_info = []

    try:
        images = _raw_page_images(page)

        for i, img_dict in enumerate(images):
            try:
                if _bbox_is_skippable(img_dict):
                    continue
                # Try to get the actual image stream from the PDF
                img_stream = None
                y_pos = 0

                # Method A: If img_dict has 'stream' key, use it directly
                if "stream" in img_dict and hasattr(img_dict["stream"], "get_data"):
                    try:
                        img_bytes = img_dict["stream"].get_data()

                        # Try to open as PIL Image to validate/decode
                        pil_img = Image.open(io.BytesIO(img_bytes))
                        if should_skip_image(pil_img):
                            continue

                        # Convert to RGB if needed (handle CMYK, etc.)
                        if pil_img.mode not in ("RGB", "L"):
                            pil_img = pil_img.convert("RGB")

                        # Save to stream as PNG
                        img_stream = io.BytesIO()
                        pil_img.save(img_stream, format="PNG")
                        img_stream.seek(0)

                        y_pos = img_dict.get("top", 0)
                    except Exception:
                        pass

                # Method B: Fallback to rendering page region
                if img_stream is None:
                    x0 = img_dict.get("x0", 0)
                    y0 = img_dict.get("top", 0)
                    x1 = img_dict.get("x1", 0)
                    y1 = img_dict.get("bottom", 0)
                    y_pos = y0

                    # Check if dimensions are valid
                    if x1 <= x0 or y1 <= y0:
                        continue

                    # Use pdfplumber's within_bbox to crop, then render
                    # This preserves coordinate system correctly
                    bbox = (x0, y0, x1, y1)
                    cropped_page = page.within_bbox(bbox)

                    # Render at 150 DPI (balance between quality and size)
                    page_img = cropped_page.to_image(resolution=150)
                    if should_skip_image(page_img.original):
                        continue

                    # Save to stream
                    img_stream = io.BytesIO()
                    page_img.original.save(img_stream, format="PNG")
                    img_stream.seek(0)

                if img_stream:
                    images_info.append(
                        {
                            "stream": img_stream,
                            "name": f"page_{page.page_number}_img_{i}",
                            "y_pos": y_pos,
                            "y_bottom": img_dict.get("bottom", y_pos),
                        }
                    )

            except Exception:
                continue

    except Exception:
        pass

    return images_info


class PdfConverterWithOCR(DocumentConverter):
    """
    Enhanced PDF Converter with OCR support for embedded images.
    Maintains document structure while extracting text from images inline.
    """

    def __init__(self, ocr_service: Optional[LLMVisionOCRService] = None):
        super().__init__()
        self.ocr_service = ocr_service

    def accepts(
        self,
        file_stream: BinaryIO,
        stream_info: StreamInfo,
        **kwargs: Any,
    ) -> bool:
        mimetype = (stream_info.mimetype or "").lower()
        extension = (stream_info.extension or "").lower()

        if extension == ".pdf":
            return True

        if mimetype.startswith("application/pdf") or mimetype.startswith(
            "application/x-pdf"
        ):
            return True

        return False

    def convert(
        self,
        file_stream: BinaryIO,
        stream_info: StreamInfo,
        **kwargs: Any,
    ) -> DocumentConverterResult:
        if _dependency_exc_info is not None:
            raise MissingDependencyException(
                MISSING_DEPENDENCY_MESSAGE.format(
                    converter=type(self).__name__,
                    extension=".pdf",
                    feature="pdf",
                )
            ) from _dependency_exc_info[1].with_traceback(
                _dependency_exc_info[2]
            )  # type: ignore[union-attr]

        # Get OCR service if available (from kwargs or instance)
        ocr_service: LLMVisionOCRService | None = (
            kwargs.get("ocr_service") or self.ocr_service
        )

        # Read PDF into BytesIO
        file_stream.seek(0)
        pdf_bytes = io.BytesIO(file_stream.read())

        is_vlm = isinstance(ocr_service, LLMVisionOCRService)
        if is_vlm and getattr(ocr_service, "full_page_pdf", False):
            return DocumentConverterResult(markdown=self._ocr_full_pages(pdf_bytes, ocr_service))

        markdown_content = []
        seen_hashes: dict[str, str] = {}

        try:
            with pdfplumber.open(pdf_bytes) as pdf:
                for page_num, page in enumerate(pdf.pages, 1):
                    markdown_content.append(f"\n## Page {page_num}\n")
                    raw_text = (page.extract_text() or "").strip()

                    # If OCR is enabled, interleave text and images by position
                    if ocr_service:
                        raw_imgs = _raw_page_images(page)
                        # Full-page OCR/Vision only when page is sparse/scanned or tiled (>8 strips).
                        if (len(raw_imgs) > 8 and len(raw_text) < 100) or (is_vlm and len(raw_text) < 80):
                            ocr_block = _ocr_rendered_page(page, ocr_service)
                            if ocr_block:
                                markdown_content.append(ocr_block)
                            continue
                        images_on_page = self._extract_page_images(page)

                        if images_on_page:
                            lines_with_y = _extract_lines_with_y(page, raw_text, use_words=is_vlm)

                            # Analyze embedded images (with nearby caption context and hash dedup)
                            image_data = []
                            for img_info in images_on_page:
                                ctx = _nearby_text_context(
                                    lines_with_y, img_info["y_pos"], img_info.get("y_bottom")
                                )
                                block = analyze_embedded_image(
                                    ocr_service,
                                    img_info["stream"],
                                    seen_hashes=seen_hashes,
                                    context=ctx,
                                )
                                if block:
                                    image_data.append(
                                        {
                                            "y_pos": img_info["y_pos"],
                                            "name": img_info["name"],
                                            "block": block,
                                            "type": "image",
                                        }
                                    )

                            if not image_data:
                                if raw_text:
                                    markdown_content.append(raw_text)
                                continue

                            # Add text items
                            content_items = [
                                {
                                    "y_pos": item["y"],
                                    "text": item["text"],
                                    "type": "text",
                                }
                                for item in lines_with_y
                                if item["text"]
                            ]
                            content_items.extend(image_data)

                            # Sort all items by Y position (top to bottom)
                            content_items.sort(key=lambda x: x["y_pos"])

                            # Build markdown by interleaving text and images
                            for item in content_items:
                                if item["type"] == "text":
                                    markdown_content.append(item["text"])
                                else:  # image
                                    markdown_content.append(f"\n\n{item['block']}\n")
                        else:
                            # No images detected - just extract regular text
                            if raw_text:
                                markdown_content.append(raw_text)
                    else:
                        # No OCR, just extract text
                        if raw_text:
                            markdown_content.append(raw_text)

                # Build final markdown
                markdown = "\n\n".join(markdown_content).strip()

                # Fallback to pdfminer if empty
                if not markdown:
                    pdf_bytes.seek(0)
                    markdown = pdfminer.high_level.extract_text(pdf_bytes)

        except OCRFatalError:
            raise
        except Exception:
            # Fallback to pdfminer
            try:
                pdf_bytes.seek(0)
                markdown = pdfminer.high_level.extract_text(pdf_bytes)
            except Exception:
                markdown = ""

        # Final fallback: If still empty/whitespace and OCR is available,
        # treat as scanned PDF and OCR full pages
        if ocr_service and (not markdown or not markdown.strip()):
            pdf_bytes.seek(0)
            markdown = self._ocr_full_pages(pdf_bytes, ocr_service)

        return DocumentConverterResult(markdown=markdown)

    def _extract_page_images(
        self, page_or_bytes: Any, page_num: Optional[int] = None
    ) -> list[dict]:
        """
        Extract images from a PDF page using pdfplumber.

        Args:
            page_or_bytes: A pdfplumber Page object or PDF file as BytesIO
            page_num: Page number (1-indexed), used only if page_or_bytes is BytesIO

        Returns:
            List of image info dicts with 'stream', 'bbox', 'name', 'y_pos'
        """
        images = []

        if hasattr(page_or_bytes, "images") or hasattr(page_or_bytes, "objects"):
            # Already a pdfplumber Page object
            images = _extract_images_from_page(page_or_bytes)
        else:
            try:
                page_or_bytes.seek(0)
                with pdfplumber.open(page_or_bytes) as pdf:
                    if page_num is not None and page_num <= len(pdf.pages):
                        page = pdf.pages[page_num - 1]  # 0-indexed
                        images = _extract_images_from_page(page)
            except Exception:
                pass

        # Sort by vertical position (top to bottom)
        images.sort(key=lambda x: x["y_pos"])

        return images

    def _ocr_full_pages(
        self, pdf_bytes: io.BytesIO, ocr_service: LLMVisionOCRService
    ) -> str:
        """
        Fallback for scanned PDFs: Convert entire pages to images and OCR them.
        Used when text extraction returns empty/whitespace results.

        Args:
            pdf_bytes: PDF file as BytesIO
            ocr_service: OCR service to use

        Returns:
            Markdown text extracted from OCR of full pages
        """
        markdown_parts = []

        try:
            pdf_bytes.seek(0)
            with pdfplumber.open(pdf_bytes) as pdf:
                for page_num, page in enumerate(pdf.pages, 1):
                    try:
                        markdown_parts.append(f"\n## Page {page_num}\n")
                        markdown_parts.append(
                            _ocr_rendered_page(page, ocr_service)
                            or "*[No text could be extracted from this page]*"
                        )

                    except OCRFatalError:
                        raise
                    except Exception as e:
                        markdown_parts.append(
                            f"*[Error processing page {page_num}: {str(e)}]*"
                        )
                        continue

        except OCRFatalError:
            raise
        except Exception:
            # pdfplumber failed (e.g. malformed EOF) — try PyMuPDF for rendering
            markdown_parts = []
            try:
                import fitz  # PyMuPDF

                pdf_bytes.seek(0)
                doc = fitz.open(stream=pdf_bytes.read(), filetype="pdf")
                for page_num in range(1, doc.page_count + 1):
                    try:
                        markdown_parts.append(f"\n## Page {page_num}\n")
                        page = doc[page_num - 1]
                        mat = fitz.Matrix(200 / 72, 200 / 72)  # 200 DPI
                        pix = page.get_pixmap(matrix=mat)
                        img_stream = io.BytesIO(pix.tobytes("png"))
                        img_stream.seek(0)

                        ocr_result = ocr_service.extract_text(img_stream)

                        if ocr_result.text.strip():
                            text = ocr_result.text.strip()
                            markdown_parts.append(f"*[Image OCR]\n{text}\n[End OCR]*")
                        else:
                            markdown_parts.append(
                                "*[No text could be extracted from this page]*"
                            )

                    except OCRFatalError:
                        raise
                    except Exception as e:
                        markdown_parts.append(
                            f"*[Error processing page {page_num}: {str(e)}]*"
                        )
                        continue
                    finally:
                        if "pix" in locals():
                            del pix
                        if "img_stream" in locals() and img_stream:
                            try:
                                img_stream.close()
                            except Exception:
                                pass
                doc.close()
            except OCRFatalError:
                raise
            except Exception:
                return "*[Error: Could not process scanned PDF]*"

        return "\n\n".join(markdown_parts).strip()
