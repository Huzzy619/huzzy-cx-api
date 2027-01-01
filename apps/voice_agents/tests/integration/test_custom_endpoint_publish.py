"""A custom endpoint id the workers do not have fails at publish, not on a call."""

import pytest

from apps.common.exceptions import ValidationError
from apps.voice_agents.services.sessions.facade import (
    create_voice_agent,
    create_voice_agent_version,
    publish_voice_agent_version,
)

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

_CONFIG = {
    "greeting": "Hello",
    "tools": [],
    "pipeline": {
        "llm": {"provider": "custom_openai", "custom_endpoint_id": "yoruba-llm"}
    },
}


async def _draft(organisation, contact_centre):
    agent = await create_voice_agent(
        organisation=organisation, contact_centre=contact_centre, name="Custom"
    )
    return await create_voice_agent_version(voice_agent=agent, config=dict(_CONFIG))


async def test_publish_rejects_an_endpoint_no_worker_has(
    organisation, contact_centre, settings
):
    settings.VOICE_CUSTOM_ENDPOINT_IDS = ["something-else"]
    version = await _draft(organisation, contact_centre)

    with pytest.raises(ValidationError, match="yoruba-llm"):
        await publish_voice_agent_version(version=version)


async def test_publish_accepts_a_registered_endpoint(
    organisation, contact_centre, settings
):
    settings.VOICE_CUSTOM_ENDPOINT_IDS = ["yoruba-llm"]
    version = await _draft(organisation, contact_centre)
    published = await publish_voice_agent_version(version=version)
    assert published.status == "published"


async def test_catalog_lists_registered_endpoint_ids(settings):
    from apps.voice_agents.views.agents import get_provider_catalog

    settings.VOICE_CUSTOM_ENDPOINT_IDS = ["yoruba-llm"]
    catalog = await get_provider_catalog.__wrapped__(None)
    assert catalog["custom_endpoints"] == [{"id": "yoruba-llm"}]
