"""AI Vision provider list: endpoints, key rules and older saved settings."""
from markitdown_gui import PROVIDERS, ai_endpoint, ai_ready, ocr_mode, provider_of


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
