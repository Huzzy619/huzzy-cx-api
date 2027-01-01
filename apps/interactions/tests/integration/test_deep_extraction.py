"""Deep extraction fills a fixed schema from the redacted transcript."""

from unittest.mock import patch

import pytest
from django.test import override_settings

from apps.interactions.models import InteractionEvent, InteractionSummary
from apps.interactions.services.postcall.deep_extraction import DeepExtraction
from apps.interactions.services.postcall.enrichment import extract_deep
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]


class FakeModel:
    model_name = "fake"

    def __init__(self):
        self.seen = []

    def with_structured_output(self, schema):
        assert schema is DeepExtraction
        model = self

        class Bound:
            async def ainvoke(self, messages):
                model.seen.append(messages)
                return DeepExtraction(
                    intents=["card_not_received"],
                    follow_ups=["Reissue the card"],
                    resolution="handed_off",
                )

        return Bound()


async def _call(interaction, *, enabled: bool):
    version = await factories.VoiceAgentVersionFactory.create(
        config={"greeting": "Hi", "post_call_data_extraction": enabled}
    )
    await factories.VoiceSessionFactory.create(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        voice_agent_version=version,
    )

    await InteractionEvent.objects.acreate(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        event_type="transcript.line",
        payload={"text": "My card 12345678901 never came, email ada@x.com"},
    )

    await InteractionSummary.objects.acreate(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        version=1,
        structured_outcome={"topic": "card"},
    )


async def _run(interaction):
    return await extract_deep(
        interaction_id=interaction.id, organisation_id=interaction.organisation_id
    )


async def test_extraction_is_stored_with_the_summary(interaction):
    await _call(interaction, enabled=True)
    model = FakeModel()
    with patch("apps.ai_core.build_chat_model", return_value=model):
        result = await _run(interaction)
        again = await _run(interaction)  # a retry returns the stored result

    assert result["status"] == "completed"
    assert result["intents"] == ["card_not_received"]
    assert again == result
    assert len(model.seen) == 1
    sent = model.seen[0][1]["content"]
    assert "12345678901" not in sent and "ada@x.com" not in sent
    summary = await InteractionSummary.objects.aget(interaction=interaction)
    assert summary.structured_outcome["topic"] == "card"
    assert summary.structured_outcome["deep"]["resolution"] == "handed_off"


@override_settings(AI_MODEL="", OPENAI_API_KEY="", ANTHROPIC_API_KEY="")
async def test_no_model_means_skipped(interaction):
    await _call(interaction, enabled=True)
    result = await _run(interaction)
    assert result == {"status": "skipped", "reason": "deep_extraction_unavailable"}
