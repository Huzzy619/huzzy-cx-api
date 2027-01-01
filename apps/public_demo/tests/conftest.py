from unittest.mock import AsyncMock, patch

import pytest
from asgiref.sync import async_to_sync
from ninja.testing import TestAsyncClient

from apps.public_demo.models import DemoAgent, DemoSettings
from apps.public_demo.repositories.demo import DEMO_WORKSPACE_SLUG
from apps.public_demo.services.publishing import agent_config
from apps.public_demo.starting_agents import STARTING_AGENTS
from apps.voice_agents.services.sessions.facade import (
    create_voice_agent_version,
    publish_voice_agent_version,
)
from testkit import factories


class Gone(Exception):
    """What the media server answers for a room that doesn't exist."""

    code = "not_found"


@pytest.fixture(autouse=True)
def demo_settings(settings):
    settings.TRUSTED_PROXY_COUNT = 0
    settings.LIVEKIT_URL = "ws://media.invalid:7880"
    settings.LIVEKIT_PUBLIC_URL = "ws://media.invalid:7880"
    settings.LIVEKIT_API_KEY = "devkey"
    settings.LIVEKIT_API_SECRET = "secret_dev_key_koracx_32chars_min"


@pytest.fixture(autouse=True)
def media():
    """The media server. Tests never reach a real one."""

    control = AsyncMock()
    control.list_participants.return_value = []

    places = (
        "apps.voice_agents.services.sessions.simulation",
        "apps.public_demo.services.calls",
        "apps.public_demo.services.catalogue",
        "apps.public_demo.services.housekeeping",
    )

    patches = [
        patch(f"{place}.get_livekit_control", return_value=control) for place in places
    ]
    for each in patches:
        each.start()

    yield control

    for each in patches:
        each.stop()


@pytest.fixture
def workspace(db):
    organisation = async_to_sync(factories.OrganisationFactory.create)(
        slug=DEMO_WORKSPACE_SLUG
    )
    centre = async_to_sync(factories.ContactCentreFactory.create)(
        organisation=organisation
    )
    return organisation, centre


@pytest.fixture
def make_agent(workspace):
    async def make(slug="bank", *, publish=True, workspace=workspace, **config):
        organisation, centre = workspace
        voice_agent = await factories.VoiceAgentFactory.create(
            organisation=organisation, contact_centre=centre
        )
        bank = STARTING_AGENTS[1]
        base = agent_config(
            greeting=bank.greeting,
            instructions=bank.instructions,
            voice=bank.voice,
            source_id="8d9b9f0e-2f43-4a56-9a42-0d5d3c1a7e11",
        )

        version = await create_voice_agent_version(
            voice_agent=voice_agent, config={**base, **config}
        )

        if publish:
            await publish_voice_agent_version(version=version)

        return await DemoAgent.objects.acreate(
            slug=slug,
            name=slug.title(),
            description="A sample business.",
            suggestions=["Hello"],
            voice="lindiwe",
            voice_agent=voice_agent,
        )

    return make


@pytest.fixture
def demo(db):
    """Change the demo's settings, as staff do in the admin."""

    async def change(**fields):
        row = await DemoSettings.objects.afirst() or DemoSettings()
        for name, value in fields.items():
            setattr(row, name, value)

        await row.asave()

    return change


@pytest.fixture
def api():
    from config.api import api as kora_api

    client = TestAsyncClient(kora_api)

    class Visitor:
        def __init__(self, ip="203.0.113.7"):
            self.meta = {"REMOTE_ADDR": ip}

        async def agents(self):
            return (await client.get("/public/demo-agents")).json()["agents"]

        async def start(self, slug="bank", **payload):
            return await client.post(
                f"/public/demo-agents/{slug}/calls", json=payload, META=self.meta
            )

        async def end(self, call_id, end_token):
            return await client.post(
                f"/public/demo-calls/{call_id}/end", json={"end_token": end_token}
            )

        async def get(self, path):
            return await client.get(path)

    return Visitor
