"""Agents publish only with a language their speech models accept."""

import importlib

import pytest
from asgiref.sync import sync_to_async
from django.apps import apps as django_apps

from apps.common.exceptions import ValidationError
from apps.voice_agents.models import VoiceAgentVersion
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]


async def test_publish_refuses_a_language_deepgram_rejects(
    organisation, contact_centre
):
    from apps.voice_agents.services.sessions.facade import (
        create_voice_agent_version,
        publish_voice_agent_version,
    )

    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    version = await create_voice_agent_version(
        voice_agent=agent,
        config={"greeting": "Hi", "language": "en-NG", "tools": []},
    )

    with pytest.raises(ValidationError, match="deepgram/nova-3"):
        await publish_voice_agent_version(version=version)


async def test_migration_moves_en_ng_into_locale(organisation, contact_centre):
    migration = importlib.import_module(
        "apps.voice_agents.migrations.0012_language_provider_codes"
    )
    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    old = await VoiceAgentVersion.objects.acreate(
        voice_agent=agent,
        version=1,
        config={"greeting": "Hi", "language": "en-NG", "tools": []},
    )

    french = await VoiceAgentVersion.objects.acreate(
        voice_agent=agent,
        version=2,
        config={"greeting": "Salut", "language": "fr", "tools": []},
    )

    await sync_to_async(migration._to_provider_codes)(django_apps, None)

    await old.arefresh_from_db()
    await french.arefresh_from_db()
    assert old.config["language"] == "en"
    assert old.config["locale"] == "en-NG"
    assert french.config == {"greeting": "Salut", "language": "fr", "tools": []}

    await sync_to_async(migration._to_locale_codes)(django_apps, None)
    await old.arefresh_from_db()
    assert old.config["language"] == "en-NG"
    assert "locale" not in old.config
