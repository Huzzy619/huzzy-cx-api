"""Chat-model configuration and provider selection."""

import pytest
from django.test import override_settings

from apps.ai_core.chat import build_chat_model, chat_model_configured

pytestmark = pytest.mark.unit


def _capture_model(monkeypatch):
    seen = {}

    def fake_init(model, **kwargs):  # noqa: ARG001
        seen["model"] = model
        return object()

    monkeypatch.setattr("langchain.chat_models.init_chat_model", fake_init)
    monkeypatch.setattr(
        "apps.ai_core.chat._mirror_provider_keys_into_environ", lambda: None
    )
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
