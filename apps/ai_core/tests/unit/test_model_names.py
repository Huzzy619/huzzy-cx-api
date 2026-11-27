"""Voice agents store models as ``provider/model``; LangChain wants a colon."""

import pytest

from apps.ai_core.chat import _normalise_model_name


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("openai/gpt-4o-mini", "openai:gpt-4o-mini"),
        ("anthropic/claude-haiku-4-5", "anthropic:claude-haiku-4-5"),
        ("gpt-4o-mini", "openai:gpt-4o-mini"),
        ("openai:gpt-4o-mini", "openai:gpt-4o-mini"),
        ("google_genai:gemini-2.0-flash", "google_genai:gemini-2.0-flash"),
        # A slash that is part of the model's own name is left alone.
        ("meta-llama/Llama-3-8b", "openai:meta-llama/Llama-3-8b"),
        ("openai:org/custom-model", "openai:org/custom-model"),
    ],
)
def test_model_names_reach_langchain_in_its_form(given, expected):
    assert _normalise_model_name(given) == expected
