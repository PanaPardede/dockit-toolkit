"""AI Vision provider list: endpoints, key rules, older saved settings, and endpoint check."""
import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

from markitdown_gui import (
    PROVIDERS,
    ai_endpoint,
    ai_ready,
    check_vlm_endpoint,
    create_markitdown_instance,
    ensure_local_ollama_running,
    ensure_local_vlm_running,
    ocr_mode,
    provider_of,
    stop_owned_local_servers,
)


def test_known_provider_uses_its_own_address():
    url, model = ai_endpoint({"provider": "openrouter", "base_url": "http://ignored"})
    assert url == "https://openrouter.ai/api/v1" and model


def test_local_provider_keeps_edited_address_and_needs_no_key():
    s = {"provider": "ollama", "base_url": "http://localhost:9999/v1", "ai_vision_enabled": True}
    assert ai_endpoint(s)[0] == "http://localhost:9999/v1"
    assert ai_ready(s) and ocr_mode(s) == "ai"


def test_cloud_provider_still_needs_a_key():
    s = {"provider": "groq", "ai_vision_enabled": True, "api_key": " "}
    assert not ai_ready(s) and ocr_mode(s) == "offline"
    s["api_key"] = "k"
    assert ai_ready(s)


def test_old_settings_with_custom_url_become_custom():
    s = {"provider": "openai", "base_url": "https://example.test/v1"}
    assert provider_of(s)[0] == "custom"
    assert ai_endpoint(s)[0] == "https://example.test/v1"


def test_unknown_provider_falls_back_to_custom():
    assert provider_of({"provider": "nope"})[0] == "custom"


def test_every_provider_has_what_the_dialog_reads():
    for info in PROVIDERS.values():
        assert {"label", "url", "models", "key_url", "needs_key", "edit_url"} <= set(info)
    assert PROVIDERS["ollama"]["models"][0] == "qwen3-vl:2b-instruct"
    assert PROVIDERS["llama_cpp"]["url"] == "http://localhost:8080/v1"
    assert not PROVIDERS["llama_cpp"]["needs_key"]


def test_local_provider_sets_vram_pixel_cap():
    for cfg, expected in (
        ({"ai_vision_enabled": True, "provider": "ollama", "model": "qwen3-vl:2b"}, 2_048_000),
        ({"ai_vision_enabled": True, "provider": "llama_cpp", "model": "PaddleOCR-VL-1.6"}, 2_048_000),
        ({"ai_vision_enabled": True, "provider": "openai", "api_key": "k", "model": "gpt-4o"}, None),
    ):
        md, err, ai = create_markitdown_instance(cfg)
        assert err is None and ai
        services = [c.converter.ocr_service for c in md._converters
                    if getattr(c.converter, "ocr_service", None)]
        assert services[0].max_image_pixels == expected


def test_check_vlm_endpoint_statuses():
    class _Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    seen_headers = {}

    def _capture(req, **kw):
        seen_headers.update(dict(req.header_items()))
        return _Resp(json.dumps({"data": [{"id": "qwen3-vl:2b"}]}).encode("utf-8"))

    with patch("urllib.request.urlopen", side_effect=_capture):
        ok, msg = check_vlm_endpoint("http://localhost:11434/v1", "qwen3-vl:2b", api_key="secret")
        assert ok and "[OK]" in msg
        assert seen_headers.get("Authorization") == "Bearer secret"
        ok2, msg2 = check_vlm_endpoint("http://localhost:11434/v1", "missing:7b")
        assert not ok2 and "ollama pull missing:7b" in msg2

    ok_bad_url, msg_bad_url = check_vlm_endpoint("ftp://bad.example/v1", "qwen3-vl:2b")
    assert not ok_bad_url and "[FAIL]" in msg_bad_url

    for weird in (b"[]", b'{"data": null}'):
        with patch("urllib.request.urlopen", side_effect=lambda *a, b=weird, **kw: _Resp(b)):
            ok_w, msg_w = check_vlm_endpoint("http://localhost:11434/v1", "qwen3-vl:2b")
            assert ok_w and "[OK]" in msg_w

    http_err = urllib.error.HTTPError("http://localhost:11434/v1/models", 401, "Unauthorized", {}, None)
    with patch("urllib.request.urlopen", side_effect=http_err):
        ok_http, msg_http = check_vlm_endpoint("http://localhost:11434/v1", "qwen3-vl:2b")
        assert not ok_http and "HTTP 401" in msg_http

    with patch("urllib.request.urlopen", side_effect=OSError("connection refused")):
        ok3, msg3 = check_vlm_endpoint("http://localhost:11434/v1", "qwen3-vl:2b")
        assert not ok3 and "[FAIL]" in msg3


def test_ensure_local_ollama_running():
    assert not ensure_local_vlm_running("http://localhost:1234/v1")
    assert not ensure_local_ollama_running("https://api.openai.com/v1")

    with patch("urllib.request.urlopen", return_value=MagicMock()), patch("subprocess.Popen") as popen:
        assert ensure_local_ollama_running("http://localhost:11434/v1")
        popen.assert_not_called()

    calls = {"n": 0}
    def _flaky(*_a, **_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("down")
        return MagicMock()

    with (
        patch("urllib.request.urlopen", side_effect=_flaky),
        patch("shutil.which", return_value="ollama.exe"),
        patch("os.path.isfile", return_value=True),
        patch("subprocess.Popen") as popen,
    ):
        assert ensure_local_ollama_running("http://127.0.0.1:11434/v1", timeout=2.0)
        assert popen.call_args[0][0] == ["ollama.exe", "serve"]
        import os, subprocess
        if os.name == "nt":
            flags = popen.call_args[1].get("creationflags", 0)
            assert flags & subprocess.CREATE_NO_WINDOW
            assert not (flags & subprocess.DETACHED_PROCESS)

    calls_llama = {"n": 0}
    def _flaky_llama(*_a, **_kw):
        calls_llama["n"] += 1
        if calls_llama["n"] == 1:
            raise OSError("down")
        return MagicMock()

    with (
        patch("urllib.request.urlopen", side_effect=_flaky_llama),
        patch("markitdown_gui._find_llama_server_cmd", return_value=["llama-server.exe", "--port", "8080"]),
        patch("subprocess.Popen") as popen,
    ):
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        popen.return_value = mock_proc
        assert ensure_local_vlm_running("http://localhost:8080/v1", model="PaddleOCR-VL-1.6", timeout=2.0)
        assert popen.call_args[0][0] == ["llama-server.exe", "--port", "8080"]
        stop_owned_local_servers()
        assert mock_proc.terminate.call_count >= 1
