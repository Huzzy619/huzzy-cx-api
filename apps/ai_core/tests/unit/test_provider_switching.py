"""Changing ``AI_MODEL`` must be enough to change provider or model.

Uses the real LangChain classes and builds request payloads without sending
them, so no model is called.
"""

from typing import Literal

import pytest
from django.test import override_settings
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

from apps.ai_core.chat import build_chat_model, structured_model

pytestmark = [
    pytest.mark.unit,
    pytest.mark.filterwarnings("error:You are attempting to use structured output"),
]


class Verdict(BaseModel):
    kind: Literal["yes", "no"]
    reasons: list[str] = Field(default_factory=list, max_length=3)


def _keys(test):
    return override_settings(
        OPENAI_API_KEY="test-key", ANTHROPIC_API_KEY="test-key", AI_GATEWAY_URL=""
    )(test)


def _payload(model) -> dict:
    return model._get_request_payload([HumanMessage(content="hi")])


def _sent_temperature(payload: dict):
    """The SDK takes it either as an argument or through ``extra_body``."""

    return payload.get(
        "temperature", (payload.get("extra_body") or {}).get("temperature")
    )


@pytest.mark.parametrize(
    "name",
    [
        "anthropic:claude-sonnet-5-5",
        "anthropic:claude-sonnet-4-6",
        "anthropic:claude-haiku-5-5",
        "anthropic:claude-newer-than-the-library",
        "openai:o3",
        "openai:gpt-6-luna",
    ],
)
@_keys
def test_no_temperature_for_models_that_refuse_one(name):
    model = build_chat_model(model=name, temperature=0.2)

    assert _sent_temperature(_payload(model)) is None


@_keys
def test_temperature_reaches_models_that_take_one():
    model = build_chat_model(model="openai:gpt-4.1", temperature=0.2)

    assert _sent_temperature(_payload(model)) == 0.2


@pytest.mark.parametrize(
    "name", ["anthropic:claude-sonnet-5-5", "anthropic:claude-sonnet-4-6"]
)
@_keys
def test_claude_structured_output_uses_the_json_schema(name):
    """Forced tool calls are refused by thinking models."""

    chain = structured_model(build_chat_model(model=name), Verdict)

    assert chain.first.kwargs["output_config"]["format"]["type"] == "json_schema"


@_keys
def test_other_providers_keep_their_own_structured_output():
    chain = structured_model(build_chat_model(model="openai:gpt-4.1"), Verdict)

    assert "output_config" not in chain.first.kwargs
