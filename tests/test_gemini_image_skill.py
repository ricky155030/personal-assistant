import base64
import importlib.util
import io
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import pytest
from PIL import Image

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[1]
    / ".agents"
    / "skills"
    / "gemini-image-gen"
    / "scripts"
    / "generate_image.py"
)
_SPEC = importlib.util.spec_from_file_location("gemini_generate_image", _SCRIPT_PATH)
assert _SPEC and _SPEC.loader
mod = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mod)


def _make_image_bytes(fmt: str = "PNG", size: Tuple[int, int] = (120, 80), mode: str = "RGB", color=(10, 120, 200)) -> bytes:
    buf = io.BytesIO()
    img = Image.new(mode, size, color)
    img.save(buf, format=fmt)
    return buf.getvalue()


class _FakeClient:
    """Mock httpx.Client capturing requests and returning scripted responses/exceptions."""

    def __init__(self, handler, timeout: float = 180.0):
        self._handler = handler
        self.timeout = timeout

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def post(self, url: str, **kwargs) -> httpx.Response:
        return self._handler(url, kwargs)


def test_resolve_gateway_urls_precedence(monkeypatch):
    monkeypatch.delenv("GEMINI_GATEWAY_URLS", raising=False)
    monkeypatch.delenv("GEMINI_GATEWAY_URL", raising=False)
    assert mod.resolve_gateway_urls() == [
        "http://127.0.0.1:8789",
        "http://127.0.0.1:8788",
        "http://127.0.0.1:8787",
        "http://127.0.0.1:8791",
    ]

    monkeypatch.setenv("GEMINI_GATEWAY_URL", "http://127.0.0.1:9000/")
    assert mod.resolve_gateway_urls() == ["http://127.0.0.1:9000"]

    monkeypatch.setenv("GEMINI_GATEWAY_URLS", "http://127.0.0.1:9001/, http://127.0.0.1:9002, http://127.0.0.1:9001")
    assert mod.resolve_gateway_urls() == ["http://127.0.0.1:9001", "http://127.0.0.1:9002"]

    assert mod.resolve_gateway_urls(["http://127.0.0.1:9999/"]) == ["http://127.0.0.1:9999"]


@pytest.mark.parametrize(
    ("fmt", "expected_ext"),
    [
        ("JPEG", ".jpg"),
        ("PNG", ".png"),
        ("WEBP", ".webp"),
    ],
)
def test_detect_image_extension_from_real_headers(fmt: str, expected_ext: str):
    raw = _make_image_bytes(fmt=fmt)
    assert mod.detect_image_extension(raw) == expected_ext


def test_detect_image_extension_rejects_invalid_bytes():
    with pytest.raises(ValueError):
        mod.detect_image_extension(b"")
    with pytest.raises(ValueError):
        mod.detect_image_extension(b"not-an-image-at-all")


def test_preprocess_downscales_over_2048px_to_jpeg_quality_92(tmp_path: Path):
    big_path = tmp_path / "huge_photo.png"
    big_bytes = _make_image_bytes(fmt="PNG", size=(4000, 3000), mode="RGBA", color=(20, 40, 60, 255))
    big_path.write_bytes(big_bytes)

    fname, out_bytes, mime, sha = mod.preprocess_image_file(big_path)
    assert fname == "huge_photo.jpg"
    assert mime == "image/jpeg"
    assert len(sha) == 64

    with Image.open(io.BytesIO(out_bytes)) as resized:
        assert resized.format == "JPEG"
        assert resized.size == (2048, 1536)


def test_preprocess_keeps_small_image_original_format(tmp_path: Path):
    small_path = tmp_path / "small.png"
    small_bytes = _make_image_bytes(fmt="PNG", size=(800, 600), mode="RGBA", color=(10, 20, 30, 128))
    small_path.write_bytes(small_bytes)

    fname, out_bytes, mime, _ = mod.preprocess_image_file(small_path)
    assert fname == "small.png"
    assert mime == "image/png"
    assert out_bytes == small_bytes


def test_prepare_edit_images_main_first_and_sha256_dedup(tmp_path: Path):
    main_bytes = _make_image_bytes(fmt="PNG", size=(200, 200), color=(255, 0, 0))
    ref1_bytes = _make_image_bytes(fmt="PNG", size=(200, 200), color=(0, 255, 0))
    ref2_bytes = _make_image_bytes(fmt="JPEG", size=(200, 200), color=(0, 0, 255))

    main_p = tmp_path / "main.png"
    dup_main_p = tmp_path / "dup_of_main.png"
    ref1_p = tmp_path / "ref1.png"
    dup_ref1_p = tmp_path / "dup_of_ref1.png"
    ref2_p = tmp_path / "ref2.jpg"

    main_p.write_bytes(main_bytes)
    dup_main_p.write_bytes(main_bytes)
    ref1_p.write_bytes(ref1_bytes)
    dup_ref1_p.write_bytes(ref1_bytes)
    ref2_p.write_bytes(ref2_bytes)

    prepared = mod.prepare_edit_images(main_p, [dup_main_p, ref1_p, dup_ref1_p, ref2_p])
    assert [item[0] for item in prepared] == ["main.png", "ref1.png", "ref2.jpg"]


def test_text_to_image_generation_and_prefix_save(tmp_path: Path):
    png_bytes = _make_image_bytes(fmt="PNG", size=(256, 256))
    b64 = base64.b64encode(png_bytes).decode("ascii")
    captured: List[Tuple[str, Dict[str, Any]]] = []

    def handler(url: str, kwargs: Dict[str, Any]) -> httpx.Response:
        captured.append((url, kwargs))
        return httpx.Response(200, json={"data": [{"b64_json": b64}]})

    result = mod.generate_image(
        prompt="minimalist nordic lamp",
        prefix="nordic_lamp",
        model="gemini-image",
        size="1024x1024",
        gateway_urls=["http://127.0.0.1:8789"],
        output_dir=tmp_path,
        timestamp="20261209_180000",
        client_factory=lambda timeout=180.0: _FakeClient(handler, timeout=timeout),
    )

    assert len(captured) == 1
    req_url, req_kwargs = captured[0]
    assert req_url == "http://127.0.0.1:8789/v1/images/generations"
    assert req_kwargs["json"] == {
        "prompt": "minimalist nordic lamp",
        "response_format": "b64_json",
        "n": 1,
        "model": "gemini-image",
        "size": "1024x1024",
    }
    assert result["mode"] == "generations"
    assert result["gateway_used"] == "http://127.0.0.1:8789"
    assert len(result["images"]) == 1
    img_info = result["images"][0]
    assert img_info["filename"] == "nordic_lamp_20261209_180000.png"
    assert img_info["format"] == "png"
    assert img_info["width"] == 256
    assert img_info["height"] == 256
    assert Path(img_info["file_path"]).read_bytes() == png_bytes
    assert img_info["url"].endswith("/reports/nordic_lamp_20261209_180000.png")


def test_image_edits_multipart_order_and_webp_output(tmp_path: Path):
    main_p = tmp_path / "main.jpg"
    ref1_p = tmp_path / "ref1.png"
    dup_p = tmp_path / "dup.jpg"
    main_bytes = _make_image_bytes(fmt="JPEG", size=(300, 200), color=(100, 10, 10))
    ref1_bytes = _make_image_bytes(fmt="PNG", size=(200, 200), color=(10, 100, 10))
    main_p.write_bytes(main_bytes)
    dup_p.write_bytes(main_bytes)
    ref1_p.write_bytes(ref1_bytes)

    out_webp = _make_image_bytes(fmt="WEBP", size=(512, 512))
    b64 = base64.b64encode(out_webp).decode("ascii")
    captured: List[Tuple[str, Dict[str, Any]]] = []

    def handler(url: str, kwargs: Dict[str, Any]) -> httpx.Response:
        captured.append((url, kwargs))
        return httpx.Response(200, json={"data": [{"b64_json": b64}]})

    out_dir = tmp_path / "reports"
    result = mod.generate_image(
        prompt="change wall color",
        main_image=main_p,
        ref_images=[dup_p, ref1_p],
        gateway_urls=["http://127.0.0.1:8789"],
        output_dir=out_dir,
        timestamp="20261209_181500",
        client_factory=lambda timeout=180.0: _FakeClient(handler, timeout=timeout),
    )

    assert len(captured) == 1
    req_url, req_kwargs = captured[0]
    assert req_url == "http://127.0.0.1:8789/v1/images/edits"
    files = req_kwargs["files"]
    assert [f[0] for f in files] == ["image[]", "image[]"]
    assert [f[1][0] for f in files] == ["main.jpg", "ref1.png"]
    assert req_kwargs["data"]["prompt"] == "change wall color"
    assert result["mode"] == "edits"
    assert result["input_images_sent"] == 2
    assert result["images"][0]["filename"] == "gen_image_20261209_181500.webp"
    assert Path(result["images"][0]["file_path"]).read_bytes() == out_webp


def test_multinode_failover_on_connection_error_and_5xx(tmp_path: Path):
    jpg_bytes = _make_image_bytes(fmt="JPEG", size=(100, 100))
    b64 = base64.b64encode(jpg_bytes).decode("ascii")
    tried_urls: List[str] = []

    def handler(url: str, kwargs: Dict[str, Any]) -> httpx.Response:
        tried_urls.append(url)
        if "8789" in url:
            raise httpx.ConnectError("connection refused")
        if "8788" in url:
            return httpx.Response(502, text="Bad Gateway")
        if "8787" in url:
            return httpx.Response(429, text="Rate limited")
        return httpx.Response(200, json={"data": [{"b64_json": b64}]})

    result = mod.generate_image(
        prompt="sunset over ocean",
        gateway_urls=[
            "http://127.0.0.1:8789",
            "http://127.0.0.1:8788",
            "http://127.0.0.1:8787",
            "http://127.0.0.1:8791",
        ],
        output_dir=tmp_path,
        timestamp="20261209_182000",
        client_factory=lambda timeout=180.0: _FakeClient(handler, timeout=timeout),
    )

    assert len(tried_urls) == 4
    assert result["gateway_used"] == "http://127.0.0.1:8791"
    assert result["images"][0]["filename"] == "gen_image_20261209_182000.jpg"


def test_failover_stops_immediately_on_400_client_error(tmp_path: Path):
    tried_urls: List[str] = []

    def handler(url: str, kwargs: Dict[str, Any]) -> httpx.Response:
        tried_urls.append(url)
        return httpx.Response(400, text="Invalid prompt")

    with pytest.raises(RuntimeError, match="HTTP 400"):
        mod.generate_image(
            prompt="bad prompt",
            gateway_urls=["http://127.0.0.1:8789", "http://127.0.0.1:8788"],
            output_dir=tmp_path,
            client_factory=lambda timeout=180.0: _FakeClient(handler, timeout=timeout),
        )
    assert len(tried_urls) == 1


def test_error_handling_validation_and_cli_exit_codes(tmp_path: Path, capsys):
    with pytest.raises(ValueError, match="Prompt"):
        mod.generate_image(prompt="   ", output_dir=tmp_path)

    with pytest.raises(ValueError, match="--ref requires --image"):
        mod.generate_image(prompt="hello", ref_images=[tmp_path / "missing.png"], output_dir=tmp_path)

    with pytest.raises(FileNotFoundError):
        mod.generate_image(prompt="hello", main_image=tmp_path / "missing.png", output_dir=tmp_path)

    rc = mod.main(["--prompt", "  ", "--output-dir", str(tmp_path)])
    assert rc == 1
    err = json.loads(capsys.readouterr().err)
    assert "error" in err
