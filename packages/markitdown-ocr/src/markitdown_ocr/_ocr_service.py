"""
OCR Service Layer for MarkItDown
Provides LLM Vision-based image text extraction.
"""

import base64
import hashlib
import io
import math
from typing import Any, BinaryIO
from dataclasses import dataclass

from markitdown import StreamInfo


_PADDLE_VL_TASKS = (
    "OCR:",
    "Table Recognition:",
    "Chart Recognition:",
)
_OLLAMA_LOCAL_OPTIONS = {"options": {"num_ctx": 4096, "repeat_penalty": 1.15}}

FIGURE_VISION_PROMPT = (
    "Write a concise plain-text figure summary using two short labeled lines (no Markdown # headings, no intro):\n"
    "Text: visible axis labels, legend items, units, or table values inside the figure.\n"
    "Visual: 1-2 sentences explaining what the diagram, chart, or photo shows and its key trend."
)


def build_figure_prompt(context: str = "") -> str:
    """Build a figure-analysis prompt, optionally grounded with nearby document context."""
    ctx = " ".join(context.split())[:280].strip()
    if ctx:
        return f"Document context near this figure: {ctx}\n{FIGURE_VISION_PROMPT}"
    return FIGURE_VISION_PROMPT


def format_ocr_block(text: str, *, is_figure: bool = False) -> str:
    """Wrap OCR/Vision output in the Markdown block marker appropriate to its role."""
    clean = text.strip()
    if not clean:
        return ""
    if is_figure:
        return f"**[Figure Description]**\n{clean}\n[End Figure]"
    return f"*[Image OCR]\n{clean}\n[End OCR]*"


def _read_image_bytes(image_or_bytes: Any) -> bytes:
    if isinstance(image_or_bytes, (bytes, bytearray)):
        return bytes(image_or_bytes)
    pos = image_or_bytes.tell()
    try:
        image_or_bytes.seek(0)
        return image_or_bytes.read()
    finally:
        image_or_bytes.seek(pos)


def analyze_embedded_image(
    ocr_service: Any,
    image_or_bytes: Any,
    seen_hashes: dict[str, str] | None = None,
    context: str = "",
    stream_info: StreamInfo | None = None,
) -> str:
    """Extract text/description from an embedded image, deduping repeated logos under AI Vision."""
    img_bytes = _read_image_bytes(image_or_bytes)
    is_vlm = isinstance(ocr_service, LLMVisionOCRService)
    if is_vlm:
        digest = hashlib.sha256(img_bytes).hexdigest()
        if seen_hashes is not None and digest in seen_hashes:
            return ""
        res = ocr_service.extract_text(
            io.BytesIO(img_bytes),
            prompt=build_figure_prompt(context),
            stream_info=stream_info,
        )
        text = res.text.strip()
        if not text:
            return ""
        if seen_hashes is not None:
            seen_hashes[digest] = text
        return format_ocr_block(text, is_figure=True)

    res = ocr_service.extract_text(io.BytesIO(img_bytes), stream_info=stream_info)
    return format_ocr_block(res.text, is_figure=False)


class OCRFatalError(Exception):
    """An OCR error that must stop the whole conversion (retrying other images is pointless)."""


class OCRQuotaExceededError(OCRFatalError):
    """Raised when LLM Vision OCR encounters a quota limit or rate limit (HTTP 429)."""


class OCRAuthError(OCRFatalError):
    """Raised when the API key, model name or endpoint is rejected (HTTP 400/401/403/404)."""


class OCRCancelledError(OCRFatalError):
    """Raised when the caller's cancel_event is set."""


def is_auth_or_config_error(exc: Exception) -> bool:
    """True for errors that will fail identically on every image (bad key, model or URL)."""
    status_code = getattr(exc, "status_code", None)
    if status_code is None:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
    if status_code in (400, 401, 403, 404):
        return True
    name = exc.__class__.__name__
    return name in ("AuthenticationError", "PermissionDeniedError", "NotFoundError", "APIConnectionError")


def is_quota_or_rate_limit_error(exc: Exception) -> bool:
    """Check if an exception is a rate limit or quota exceeded error (HTTP 429)."""
    if isinstance(exc, OCRQuotaExceededError):
        return True

    status_code = getattr(exc, "status_code", None)
    if status_code == 429:
        return True

    response = getattr(exc, "response", None)
    if response is not None and getattr(response, "status_code", None) == 429:
        return True

    cls_name = exc.__class__.__name__.lower()
    if "ratelimit" in cls_name or "quota" in cls_name:
        return True

    msg = str(exc).lower()
    keywords = ("429", "quota", "rate_limit", "rate limit", "resource_exhausted", "resourceexhausted")
    return any(kw in msg for kw in keywords)


def should_skip_image(
    image: Any,
    min_width: int = 80,
    min_height: int = 80,
    max_aspect_ratio: float = 15.0,
) -> bool:
    """
    Check if an image should be skipped for OCR based on dimensions.

    Skips images smaller than 80x80 pixels (icons, bullets, avatars)
    and images with extreme aspect ratio (> 15:1, lines/borders).

    Args:
        image: PIL Image, bytes, or BinaryIO stream
        min_width: Minimum width in pixels (default: 80)
        min_height: Minimum height in pixels (default: 80)
        max_aspect_ratio: Maximum aspect ratio allowed (default: 15.0)

    Returns:
        True if the image should be skipped, False otherwise.
    """
    try:
        from PIL import Image

        w, h = 0, 0
        if isinstance(image, Image.Image):
            w, h = image.size
        elif isinstance(image, (bytes, bytearray)):
            with Image.open(io.BytesIO(image)) as img:
                w, h = img.size
        elif hasattr(image, "read") and hasattr(image, "seek"):
            pos = image.tell()
            try:
                image.seek(0)
                with Image.open(image) as img:
                    w, h = img.size
            finally:
                image.seek(pos)
        else:
            return False

        if w <= 0 or h <= 0:
            return True

        if w < min_width or h < min_height:
            return True

        aspect_ratio = max(w / h, h / w)
        if aspect_ratio > max_aspect_ratio:
            return True

        return False
    except Exception:
        return False


@dataclass
class OCRResult:
    """Result from OCR extraction."""

    text: str
    confidence: float | None = None
    backend_used: str | None = None
    error: str | None = None


def _collapse_repeated_blocks(
    lines: list[str], min_block: int = 3, max_gap: int = 4, long_max_gap: int = 8
) -> list[str]:
    """Drop repeated consecutive/near-consecutive blocks of >= `min_block` non-empty lines."""
    ne = [(idx, line.strip()) for idx, line in enumerate(lines) if line.strip()]
    if len(ne) < min_block * 2:
        return lines

    kept_ne: list[str] = []
    drop_indices: set[int] = set()
    i = 0
    while i < len(ne):
        s = ne[i][1]
        matched_len = 0
        max_k = min(len(kept_ne), len(ne) - i)
        top_gap = long_max_gap if max_k >= 4 else max_gap
        if max_k >= min_block and s in kept_ne[-(max_k + top_gap):]:
            for k in range(max_k, min_block - 1, -1):
                gap = long_max_gap if k >= 4 else max_gap
                candidate = [ne[i + offset][1] for offset in range(k)]
                earliest = max(0, len(kept_ne) - k - gap)
                for j in range(len(kept_ne) - k, earliest - 1, -1):
                    if kept_ne[j] == s and kept_ne[j : j + k] == candidate:
                        matched_len = k
                        break
                if matched_len:
                    break
        if matched_len:
            drop_indices.update(range(ne[i][0], ne[i + matched_len - 1][0] + 1))
            i += matched_len
        else:
            kept_ne.append(s)
            i += 1

    if not drop_indices:
        return lines

    cleaned: list[str] = []
    for idx, line in enumerate(lines):
        if idx in drop_indices:
            continue
        if not line.strip() and cleaned and not cleaned[-1].strip():
            continue
        cleaned.append(line)
    return cleaned


def _dedupe_repeated_lines(text: str) -> str:
    """Collapse runaway VLM line and block repetition loops without losing normal prose or tables."""
    out: list[str] = []
    seen_long: set[str] = set()
    prev = None
    run = 0
    for line in text.splitlines():
        s = line.strip()
        if s == "[UNREADABLE]":
            if prev == s:
                continue
            run = 1
        elif len(s) > 40:
            if s in seen_long:
                continue
            seen_long.add(s)
            run = 1
        elif s and s == prev:
            run += 1
            if run > 2:
                continue
        else:
            run = 1
        prev = s
        out.append(line)
    return "\n".join(_collapse_repeated_blocks(out)).strip()


class LLMVisionOCRService:
    """OCR service using LLM vision models (OpenAI-compatible)."""

    def __init__(
        self,
        client: Any,
        model: str,
        default_prompt: str | None = None,
        compress_images: bool = True,
        cancel_event: Any = None,
        on_progress: Any = None,
        max_image_pixels: int | None = None,
        full_page_pdf: bool = False,
    ) -> None:
        """
        Initialize LLM Vision OCR service.

        Args:
            client: OpenAI-compatible client
            model: Model name (e.g., 'gpt-4o', 'qwen3-vl:2b')
            default_prompt: Default prompt for OCR extraction
            compress_images: Whether to resize and compress images before API calls
            max_image_pixels: Optional pixel-area cap (width * height) for local 6 GB GPUs
            full_page_pdf: When True, render and OCR every PDF page instead of hybrid figure-only mode
        """
        self.client = client
        self.model = model
        self.default_prompt = default_prompt or (
            "Extract all text from this image. "
            "Return ONLY the extracted text, maintaining the original "
            "layout and order. Do not add any commentary or description."
        )
        self.compress_images = compress_images
        self.cancel_event = cancel_event
        self.on_progress = on_progress  # called with the 1-based image count before each request
        self.max_image_pixels = max_image_pixels
        self.full_page_pdf = bool(full_page_pdf)
        self.images_sent = 0

    def _prepare_data_uri(
        self,
        image_stream: BinaryIO,
        should_compress: bool,
        stream_info: StreamInfo | None,
    ) -> str:
        """Encode image stream as a base64 data URI, applying EXIF transpose and resizing."""
        if should_compress:
            try:
                from PIL import Image, ImageOps

                with Image.open(image_stream) as opened:
                    img = ImageOps.exif_transpose(opened)
                    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
                        bg = Image.new("RGB", img.size, (255, 255, 255))
                        if img.mode != "RGBA":
                            img = img.convert("RGBA")
                        bg.paste(img, mask=img.split()[3])
                        img = bg
                    elif img.mode != "RGB":
                        img = img.convert("RGB")

                    resample_filter = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
                    if self.max_image_pixels and img.width * img.height > self.max_image_pixels:
                        scale = math.sqrt(self.max_image_pixels / (img.width * img.height))
                        img = img.resize(
                            (max(1, int(img.width * scale)), max(1, int(img.height * scale))),
                            resample_filter,
                        )
                    # Max 1600px: 1024px made small print on full A4 scans unreadable
                    img.thumbnail((1600, 1600), resample_filter)

                    out_stream = io.BytesIO()
                    img.save(out_stream, format="JPEG", quality=85, optimize=True)
                    b64_jpeg = base64.b64encode(out_stream.getvalue()).decode("utf-8")
                    return f"data:image/jpeg;base64,{b64_jpeg}"
            except Exception:
                pass

        image_stream.seek(0)
        content_type: str | None = stream_info.mimetype if stream_info else None
        if not content_type:
            try:
                from PIL import Image

                image_stream.seek(0)
                with Image.open(image_stream) as img:
                    fmt = img.format.lower() if img.format else "png"
                    content_type = f"image/{fmt}"
            except Exception:
                content_type = "image/png"

        image_stream.seek(0)
        base64_image = base64.b64encode(image_stream.read()).decode("utf-8")
        return f"data:{content_type};base64,{base64_image}"

    def _call_chat(
        self,
        prompt_text: str,
        data_uri: str,
        temperature: float | None = None,
        extra_body: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """Issue one chat-completions vision call, falling back cleanly for mocks/older clients."""
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }
        ]
        kwargs: dict[str, Any] = {"timeout": 90.0}  # dense full-page scans regularly take 20-60 s
        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if extra_body is not None:
            kwargs["extra_body"] = extra_body

        try:
            response = self.client.chat.completions.create(model=self.model, messages=messages, **kwargs)
        except TypeError:
            # Fallback for clients/mocks that only accept (model, messages)
            response = self.client.chat.completions.create(model=self.model, messages=messages)

        text = response.choices[0].message.content
        return text.strip() if text else ""

    def extract_text(
        self,
        image_stream: BinaryIO,
        prompt: str | None = None,
        stream_info: StreamInfo | None = None,
        compress_images: bool | None = None,
        **kwargs: Any,
    ) -> OCRResult:
        """Extract text using LLM vision."""
        if self.client is None:
            return OCRResult(
                text="",
                backend_used="llm_vision",
                error="LLM client not configured",
            )

        if self.cancel_event is not None and self.cancel_event.is_set():
            raise OCRCancelledError("Cancelled by user")
        self.images_sent += 1
        if self.on_progress is not None:
            self.on_progress(self.images_sent)

        should_compress = self.compress_images if compress_images is None else compress_images
        base_url = str(getattr(self.client, "base_url", "") or "")
        is_local = "localhost" in base_url or "127.0.0.1" in base_url
        is_ollama = ":11434" in base_url
        is_paddle = "paddleocr-vl" in (self.model or "").lower()

        try:
            image_stream.seek(0)
            data_uri = self._prepare_data_uri(image_stream, should_compress, stream_info)

            if is_paddle:
                # PaddleOCR-VL uses short task prefixes with deterministic decoding
                parts: list[str] = []
                for task_prefix in _PADDLE_VL_TASKS:
                    if self.cancel_event is not None and self.cancel_event.is_set():
                        raise OCRCancelledError("Cancelled by user")
                    part = self._call_chat(task_prefix, data_uri, temperature=0.0)
                    if part and part not in parts:
                        parts.append(part)
                text = "\n\n".join(parts)
            else:
                actual_prompt = prompt or self.default_prompt
                text = self._call_chat(
                    actual_prompt,
                    data_uri,
                    temperature=0.0 if is_local else None,
                    max_tokens=2048 if is_local else None,
                    extra_body=_OLLAMA_LOCAL_OPTIONS if is_ollama else None,
                )

            return OCRResult(
                text=_dedupe_repeated_lines(text),
                backend_used="llm_vision",
            )
        except OCRFatalError:
            raise
        except Exception as e:
            if is_quota_or_rate_limit_error(e):
                raise OCRQuotaExceededError(f"AI Vision Quota/Rate Limit Exceeded: {e}") from e
            if is_auth_or_config_error(e):
                hint = ""
                if is_local and e.__class__.__name__ == "APIConnectionError":
                    hint = f" Local server at {base_url} is not reachable — start Ollama or llama-server first."
                elif is_local and (e.__class__.__name__ == "NotFoundError" or getattr(e, "status_code", None) == 404):
                    hint = f" Model '{self.model}' was not found — pull or load it first (e.g. ollama pull {self.model})."
                detail = str(e).rstrip(".")
                raise OCRAuthError(f"AI Vision request rejected: {detail}.{hint}" if hint else f"AI Vision request rejected: {e}") from e
            # Transient failure (timeout, 5xx): keep going, but leave a visible marker
            # instead of silently dropping this image's content.
            reason = f"{e.__class__.__name__}: {str(e)[:120]}"
            return OCRResult(
                text=f"[AI Vision failed on this image - {reason}]",
                backend_used="llm_vision",
                error=str(e),
            )
        finally:
            image_stream.seek(0)
