#!/usr/bin/env python3
"""Gemini Image Generation & Editing CLI via local gemini-ai-gateway OpenAI Images API."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import httpx
from PIL import Image, ImageOps

# Ensure project root is importable when invoked directly as a script
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

try:
    from config import settings as _app_settings
except Exception:  # pragma: no cover - fallback when config is unavailable
    _app_settings = None

DEFAULT_GATEWAY_URLS: Tuple[str, ...] = (
    "http://127.0.0.1:8789",
    "http://127.0.0.1:8788",
    "http://127.0.0.1:8787",
    "http://127.0.0.1:8791",
)
MAX_LONG_EDGE = 2048
JPEG_QUALITY = 92
DEFAULT_TIMEOUT = 180.0
RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}

_FORMAT_TO_EXT = {
    "JPEG": ".jpg",
    "JPG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
}

_FORMAT_TO_MIME = {
    "JPEG": "image/jpeg",
    "JPG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}


def resolve_gateway_urls(explicit_urls: Optional[Sequence[str]] = None) -> List[str]:
    """Resolve ordered Gateway base URLs from CLI args, environment, or defaults."""
    raw_urls: List[str] = []
    if explicit_urls:
        raw_urls = [u.strip() for u in explicit_urls if u and u.strip()]
    elif os.getenv("GEMINI_GATEWAY_URLS", "").strip():
        raw_urls = [u.strip() for u in os.getenv("GEMINI_GATEWAY_URLS", "").split(",") if u.strip()]
    elif os.getenv("GEMINI_GATEWAY_URL", "").strip():
        raw_urls = [os.getenv("GEMINI_GATEWAY_URL", "").strip()]
    else:
        raw_urls = list(DEFAULT_GATEWAY_URLS)

    deduped: List[str] = []
    seen = set()
    for url in raw_urls:
        normalized = url.rstrip("/")
        if normalized and normalized not in seen:
            seen.add(normalized)
            deduped.append(normalized)
    return deduped or list(DEFAULT_GATEWAY_URLS)


def resolve_api_key(explicit_key: Optional[str] = None) -> str:
    """Resolve optional Gateway API key."""
    if explicit_key is not None:
        return explicit_key.strip()
    return (
        os.getenv("GEMINI_GATEWAY_API_KEY", "").strip()
        or os.getenv("OPENAI_API_KEY", "").strip()
        or ""
    )


def build_report_url(filename: str) -> str:
    """Build Tailscale preview URL for a file saved in reports/."""
    if _app_settings is not None:
        return _app_settings.get_report_url(filename)
    domain = os.getenv("TAILSCALE_DOMAIN", "your-mac-mini.ts.net")
    port = os.getenv("ASSISTANT_PORT", os.getenv("PORT", "8899"))
    return f"http://{domain}:{port}/reports/{filename}"


def get_default_reports_dir() -> Path:
    """Return the configured reports directory."""
    if _app_settings is not None:
        return _app_settings.REPORTS_DIR
    return _PROJECT_ROOT / "reports"


def detect_image_extension(image_bytes: bytes) -> str:
    """Detect real image file extension (.jpg, .png, .webp) from Pillow / magic bytes."""
    if not image_bytes:
        raise ValueError("Empty image bytes")

    try:
        with Image.open(io.BytesIO(image_bytes)) as im:
            fmt = (im.format or "").upper()
            if fmt in _FORMAT_TO_EXT:
                return _FORMAT_TO_EXT[fmt]
    except Exception:
        pass

    if image_bytes.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if len(image_bytes) >= 12 and image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        return ".webp"

    raise ValueError("Unrecognized or unsupported image format")


def _to_rgb_for_jpeg(im: Image.Image) -> Image.Image:
    """Convert any Pillow image mode safely to RGB for JPEG encoding."""
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[3])
        return background
    return im.convert("RGB")


def preprocess_image_file(
    path: Path,
    *,
    max_long_edge: int = MAX_LONG_EDGE,
    jpeg_quality: int = JPEG_QUALITY,
) -> Tuple[str, bytes, str, str]:
    """Validate image with Pillow, compute content SHA-256, and downscale >2048px to JPEG."""
    if not path.is_file():
        raise FileNotFoundError(f"Input image not found: {path}")

    raw_bytes = path.read_bytes()
    content_hash = hashlib.sha256(raw_bytes).hexdigest()

    with Image.open(io.BytesIO(raw_bytes)) as opened:
        orig_format = (opened.format or "").upper()
        im = ImageOps.exif_transpose(opened)
        width, height = im.size
        long_edge = max(width, height)

        if long_edge > max_long_edge:
            scale = max_long_edge / float(long_edge)
            new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
            resized = im.resize(new_size, Image.Resampling.LANCZOS)
            rgb = _to_rgb_for_jpeg(resized)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
            return f"{path.stem}.jpg", buf.getvalue(), "image/jpeg", content_hash

    mime_type = _FORMAT_TO_MIME.get(orig_format, "application/octet-stream")
    return path.name, raw_bytes, mime_type, content_hash


def prepare_edit_images(
    main_image: Path,
    ref_images: Optional[Sequence[Path]] = None,
    *,
    max_long_edge: int = MAX_LONG_EDGE,
    jpeg_quality: int = JPEG_QUALITY,
) -> List[Tuple[str, bytes, str]]:
    """Prepare main + reference images with main first and SHA-256 deduplication."""
    prepared: List[Tuple[str, bytes, str]] = []
    seen_hashes = set()

    main_name, main_bytes, main_mime, main_hash = preprocess_image_file(
        main_image, max_long_edge=max_long_edge, jpeg_quality=jpeg_quality
    )
    seen_hashes.add(main_hash)
    prepared.append((main_name, main_bytes, main_mime))

    for ref_path in ref_images or ():
        ref_name, ref_bytes, ref_mime, ref_hash = preprocess_image_file(
            ref_path, max_long_edge=max_long_edge, jpeg_quality=jpeg_quality
        )
        if ref_hash in seen_hashes:
            continue
        seen_hashes.add(ref_hash)
        prepared.append((ref_name, ref_bytes, ref_mime))

    return prepared


def post_with_failover(
    gateway_urls: Sequence[str],
    endpoint: str,
    *,
    json_payload: Optional[Dict[str, Any]] = None,
    form_data: Optional[Dict[str, Any]] = None,
    files: Optional[List[Tuple[str, Tuple[str, bytes, str]]]] = None,
    api_key: str = "",
    timeout: float = DEFAULT_TIMEOUT,
    client_factory: Callable[..., httpx.Client] = httpx.Client,
) -> Tuple[Dict[str, Any], str]:
    """Send synchronous POST request across Gateway nodes with automatic failover."""
    headers: Dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    errors: List[str] = []
    with client_factory(timeout=timeout) as client:
        for base_url in gateway_urls:
            target_url = f"{base_url.rstrip('/')}{endpoint}"
            try:
                if files is not None:
                    resp = client.post(target_url, data=form_data or {}, files=files, headers=headers)
                else:
                    resp = client.post(target_url, json=json_payload or {}, headers=headers)
            except httpx.RequestError as exc:
                errors.append(f"{base_url}: {type(exc).__name__}: {exc}")
                continue

            if resp.status_code >= 500 or resp.status_code in RETRYABLE_STATUS_CODES:
                errors.append(f"{base_url}: HTTP {resp.status_code} {resp.text[:200]}")
                continue

            if resp.status_code >= 400:
                raise RuntimeError(
                    f"Gateway client error from {base_url} (HTTP {resp.status_code}): {resp.text[:300]}"
                )

            try:
                payload = resp.json()
            except ValueError as exc:
                errors.append(f"{base_url}: Invalid JSON response: {exc}")
                continue

            return payload, base_url

    raise RuntimeError("All Gateway nodes failed: " + " | ".join(errors))


def _sanitize_prefix(prefix: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", prefix.strip()).strip("_")
    return cleaned or "gen_image"


def save_generated_images(
    response_payload: Dict[str, Any],
    output_dir: Path,
    *,
    prefix: str = "gen_image",
    timestamp: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Decode b64_json images, detect real format extensions, and save to output_dir."""
    items = response_payload.get("data") or []
    if not items:
        raise ValueError("Gateway response contained no image data")

    output_dir.mkdir(parents=True, exist_ok=True)
    ts = timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_prefix = _sanitize_prefix(prefix)

    saved: List[Dict[str, Any]] = []
    total = len(items)
    for idx, item in enumerate(items, start=1):
        b64_data = item.get("b64_json")
        if not b64_data:
            raise ValueError(f"Image item #{idx} missing 'b64_json'")

        image_bytes = base64.b64decode(b64_data)
        ext = detect_image_extension(image_bytes)
        with Image.open(io.BytesIO(image_bytes)) as im:
            width, height = im.size

        suffix = "" if total == 1 else f"_{idx}"
        filename = f"{safe_prefix}_{ts}{suffix}{ext}"
        out_path = output_dir / filename
        out_path.write_bytes(image_bytes)

        saved.append(
            {
                "file_path": str(out_path),
                "filename": filename,
                "format": ext.lstrip("."),
                "width": width,
                "height": height,
                "url": build_report_url(filename),
            }
        )

    return saved


def generate_image(
    *,
    prompt: str,
    main_image: Optional[Path] = None,
    ref_images: Optional[Sequence[Path]] = None,
    prefix: str = "gen_image",
    model: Optional[str] = None,
    size: Optional[str] = None,
    n: int = 1,
    gateway_urls: Optional[Sequence[str]] = None,
    api_key: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT,
    output_dir: Optional[Path] = None,
    timestamp: Optional[str] = None,
    client_factory: Callable[..., httpx.Client] = httpx.Client,
) -> Dict[str, Any]:
    """Generate or edit images through Gateway OpenAI Images API and save results."""
    if not prompt or not prompt.strip():
        raise ValueError("Prompt must not be empty")
    if ref_images and main_image is None:
        raise ValueError("--ref requires --image (main image)")

    urls = resolve_gateway_urls(gateway_urls)
    resolved_key = resolve_api_key(api_key)
    target_dir = output_dir or get_default_reports_dir()

    if main_image is not None:
        prepared = prepare_edit_images(main_image, ref_images)
        files_payload = [
            ("image[]", (fname, fbytes, fmime)) for fname, fbytes, fmime in prepared
        ]
        form_data: Dict[str, Any] = {
            "prompt": prompt,
            "response_format": "b64_json",
            "n": str(n),
        }
        if model:
            form_data["model"] = model
        if size:
            form_data["size"] = size

        resp_payload, used_gateway = post_with_failover(
            urls,
            "/v1/images/edits",
            form_data=form_data,
            files=files_payload,
            api_key=resolved_key,
            timeout=timeout,
            client_factory=client_factory,
        )
        mode = "edits"
        input_count = len(prepared)
    else:
        json_payload: Dict[str, Any] = {
            "prompt": prompt,
            "response_format": "b64_json",
            "n": n,
        }
        if model:
            json_payload["model"] = model
        if size:
            json_payload["size"] = size

        resp_payload, used_gateway = post_with_failover(
            urls,
            "/v1/images/generations",
            json_payload=json_payload,
            api_key=resolved_key,
            timeout=timeout,
            client_factory=client_factory,
        )
        mode = "generations"
        input_count = 0

    images = save_generated_images(
        resp_payload,
        target_dir,
        prefix=prefix,
        timestamp=timestamp,
    )
    return {
        "mode": mode,
        "gateway_used": used_gateway,
        "input_images_sent": input_count,
        "images": images,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate or edit images via local gemini-ai-gateway OpenAI Images API."
    )
    parser.add_argument("--prompt", required=True, help="Image generation or editing prompt.")
    parser.add_argument("--image", type=Path, default=None, help="Main image path for /v1/images/edits.")
    parser.add_argument(
        "--ref",
        type=Path,
        action="append",
        default=[],
        help="Reference image path(s) for /v1/images/edits (repeatable).",
    )
    parser.add_argument("--prefix", default="gen_image", help="Output filename prefix (default: gen_image).")
    parser.add_argument("--model", default=None, help="Optional model name.")
    parser.add_argument("--size", default=None, help="Optional image size (e.g. 1024x1024).")
    parser.add_argument("--n", type=int, default=1, help="Number of images to generate (default: 1).")
    parser.add_argument(
        "--gateway-url",
        action="append",
        default=None,
        help="Override Gateway base URL (repeatable, tried in order).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"HTTP request timeout in seconds (default: {DEFAULT_TIMEOUT}).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Override output directory (default: reports/).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        result = generate_image(
            prompt=args.prompt,
            main_image=args.image,
            ref_images=args.ref,
            prefix=args.prefix,
            model=args.model,
            size=args.size,
            n=args.n,
            gateway_urls=args.gateway_url,
            timeout=args.timeout,
            output_dir=args.output_dir,
        )
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
