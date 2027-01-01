"""Chat-model configuration and provider selection."""

import pytest
from django.test import override_settings

from apps.ai_core.chat import build_chat_model, chat_model_configured

pytestmark = pytest.mark.unit


def _capture_model(monkeypatch):
    seen = {}

    def fake_init(model, **kwargs):  # noqa: ARG001
        seen["model"] = model
        seen["kwargs"] = kwargs
        return object()

    monkeypatch.setattr("langchain.chat_models.init_chat_model", fake_init)

    return seen


@override_settings(AI_MODEL="openai:gpt-4o-mini", OPENAI_API_KEY="test-key")
def test_ai_model_uses_provider_prefixed_name(monkeypatch):
    seen = _capture_model(monkeypatch)

    build_chat_model()

    assert seen["model"] == "openai:gpt-4o-mini"


@override_settings(AI_MODEL="gpt-4o-mini", OPENAI_API_KEY="test-key")
def test_bare_model_defaults_to_openai(monkeypatch):
    seen = _capture_model(monkeypatch)

    build_chat_model()

    assert seen["model"] == "openai:gpt-4o-mini"


@override_settings(
    AI_MODEL="openai:gpt-4o-mini",
    OPENAI_API_KEY="",
    ANTHROPIC_API_KEY="",
    GOOGLE_API_KEY="",
    AI_API_KEY="legacy-key",
)
def test_legacy_ai_key_does_not_enable_chat():
    assert chat_model_configured() is False


@override_settings(AI_MODEL="openai:gpt-4o-mini", OPENAI_API_KEY="test-key")
def test_provider_key_is_passed_directly_not_through_environ(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    seen = _capture_model(monkeypatch)

    build_chat_model()

    assert seen["kwargs"]["api_key"] == "test-key"
    assert "base_url" not in seen["kwargs"]

    import os

    assert "OPENAI_API_KEY" not in os.environ


@override_settings(
    AI_MODEL="openai:llama-3.1-70b",
    OPENAI_API_KEY="",
    AI_GATEWAY_URL="http://vllm.internal:8000/v1",
    AI_GATEWAY_API_KEY="gateway-key",
)
def test_gateway_url_and_key_reach_the_model(monkeypatch):
    seen = _capture_model(monkeypatch)

    assert chat_model_configured() is True
    build_chat_model()

    assert seen["kwargs"]["base_url"] == "http://vllm.internal:8000/v1"
    assert seen["kwargs"]["api_key"] == "gateway-key"


@override_settings(
    AI_MODEL="openai:gpt-4o-mini",
    OPENAI_API_KEY="",
    ANTHROPIC_API_KEY="",
    GOOGLE_API_KEY="",
    AI_GATEWAY_URL="",
    AI_GATEWAY_API_KEY="stray-key",
)
def test_gateway_key_without_gateway_url_is_ignored():
    assert chat_model_configured() is False
