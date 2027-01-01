"""Improve: suggested instructions keep the owner's rules and can target one passage."""

from types import SimpleNamespace

import pytest

from apps.common.exceptions import ValidationError
from apps.voice_agents.services.studio import refine
from apps.voice_agents.services.studio.refine import refine_prompt

pytestmark = pytest.mark.unit

PROMPT = "You are Ada.\n\n# Rules\n- Never share a PIN\n\n# Ending\n- Say goodbye"


@pytest.fixture
def model(monkeypatch):
    """A stand-in chat model that records what it was asked."""

    class Model:
        reply = "- Say goodbye warmly"
        system = ""
        human = ""

        async def ainvoke(self, messages):
            self.system, self.human = (message.content for message in messages)
            return SimpleNamespace(content=self.reply)

    async def nothing():
        return None

    fake = Model()
    monkeypatch.setattr(refine, "chat_model_configured", lambda: True)
    monkeypatch.setattr(refine, "build_chat_model", lambda **_: fake)
    monkeypatch.setattr(refine, "release_db_connection", nothing)

    return fake


async def test_a_passage_is_rewritten_alone(model):
    result = await refine_prompt(
        current_prompt=PROMPT, instruction="Warmer", passage="- Say goodbye"
    )
    assert result["passage"] == "- Say goodbye warmly"
    assert result["system_prompt"] == PROMPT
    assert PROMPT in model.human
    assert "Passage to rewrite:\n- Say goodbye" in model.human


async def test_the_whole_prompt_is_the_default(model):
    model.reply = "```\nYou are Ada, warmly.\n```"
    result = await refine_prompt(current_prompt=PROMPT, instruction="Warmer")
    assert result["system_prompt"] == "You are Ada, warmly."
    assert result["passage"] is None


async def test_the_model_is_told_to_keep_rules_and_which_tools_are_on(model):
    await refine_prompt(
        current_prompt=PROMPT, instruction="Warmer", enabled_tools=["freezeCard"]
    )
    assert (
        "Keep every existing rule about verification, privacy, approvals, money "
        "and handover" in model.system
    )
    assert "4000" not in model.system
    assert "Tools that are on: freezeCard" in model.human


async def test_a_suggestion_that_would_not_fit_is_refused_not_cut(model):
    model.reply = "x" * 8001

    with pytest.raises(ValidationError, match="too long"):
        await refine_prompt(current_prompt=PROMPT, instruction="Longer")

    model.reply = "x" * 7990

    with pytest.raises(ValidationError, match="too long"):
        await refine_prompt(
            current_prompt=PROMPT, instruction="Longer", passage="- Say goodbye"
        )


async def test_a_passage_must_come_from_the_prompt(model):
    with pytest.raises(ValidationError):
        await refine_prompt(current_prompt=PROMPT, instruction="x", passage="Nope")
