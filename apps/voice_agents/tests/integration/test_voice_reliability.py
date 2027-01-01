"""Tool schemas for the worker, dispatch retries and abandoned sessions."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from django.utils import timezone
from livekit.api import TwirpError

from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.telephony.services.livekit.control import LiveKitControl
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.stale import fail_stale_sessions
from apps.voice_agents.services.tools.specs import integration_tool_specs
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

_SCHEMA = {
    "type": "object",
    "properties": {"reference": {"type": "string"}},
    "required": ["reference"],
}


async def _tool(organisation, name, status=ToolDefinition.Status.ENABLED, **extra):
    source = await IntegrationSource.objects.acreate(
        organisation=organisation,
        name=f"src-{name}",
        source_type=IntegrationSource.SourceType.OPENAPI,
    )
    return await ToolDefinition.objects.acreate(
        organisation=organisation,
        source=source,
        name=name,
        status=status,
        **extra,
    )


async def test_worker_gets_each_tools_own_schema(organisation):
    await _tool(
        organisation,
        "getTransaction",
        description="Look up one transaction.",
        input_schema=_SCHEMA,
    )

    await _tool(organisation, "ping")
    await _tool(organisation, "disabled", status=ToolDefinition.Status.DISABLED)
    other = await factories.OrganisationFactory.create()
    await _tool(other, "foreign", input_schema=_SCHEMA)

    specs = await integration_tool_specs(
        organisation_id=organisation.id,
        names=["getTransaction", "ping", "disabled", "foreign"],
    )

    assert specs == [
        {
            "name": "getTransaction",
            "description": "Look up one transaction.",
            "parameters": _SCHEMA,
        },
        {
            "name": "ping",
            "description": "Call the ping integration.",
            "parameters": {"type": "object", "properties": {}},
        },
    ]


# --- dispatch retry ---------------------------------------------------------


class _Dispatcher:
    def __init__(self, failures):
        self.failures = list(failures)
        self.calls = 0
        self.agent_dispatch = self

    async def create_dispatch(self, request):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)

    async def aclose(self):
        pass


def _unreachable():
    return aiohttp.ClientConnectorError(
        connection_key=AsyncMock(), os_error=OSError("refused")
    )


async def _dispatch(fake):
    control = LiveKitControl(url="ws://lk", api_key="k", api_secret="s" * 32)
    with (
        patch("apps.telephony.services.livekit.control.LiveKitAPI", return_value=fake),
        patch(
            "apps.telephony.services.livekit.control.asyncio.sleep",
            new_callable=AsyncMock,
        ),
    ):
        await control.create_agent_dispatch(room_name="r", agent_name="a", metadata={})


@pytest.mark.parametrize(
    "error",
    [_unreachable(), TwirpError("unavailable", "restarting", status=503)],
)
async def test_dispatch_retries_when_the_server_never_took_it(error):
    fake = _Dispatcher([error, error])
    await _dispatch(fake)
    assert fake.calls == 3


async def test_dispatch_gives_up_after_three_attempts():
    fake = _Dispatcher([_unreachable() for _ in range(5)])

    with pytest.raises(aiohttp.ClientConnectorError):
        await _dispatch(fake)

    assert fake.calls == 3


@pytest.mark.parametrize(
    "error",
    [
        # It may have been created: a retry could put two agents on the call.
        TimeoutError(),
        TwirpError("permission_denied", "bad key", status=401),
    ],
)
async def test_dispatch_does_not_retry_ambiguous_or_permanent_errors(error):
    fake = _Dispatcher([error])

    with pytest.raises(type(error)):
        await _dispatch(fake)

    assert fake.calls == 1


# --- abandoned sessions -----------------------------------------------------


@pytest.fixture
def _livekit(settings):
    settings.LIVEKIT_URL = "ws://livekit:7880"
    settings.LIVEKIT_API_KEY = "devkey"
    settings.LIVEKIT_API_SECRET = "secret_dev_key_koracx_32chars_min"


async def _session(room, *, age_minutes, status=VoiceSession.Status.INITIALIZING):
    session = await factories.VoiceSessionFactory.create(room_name=room, status=status)
    await VoiceSession.objects.filter(pk=session.pk).aupdate(
        created_at=timezone.now() - timedelta(minutes=age_minutes)
    )
    return session


async def _statuses(*sessions):
    return [(await VoiceSession.objects.aget(pk=s.pk)).status for s in sessions]


async def test_old_sessions_without_a_room_are_failed(_livekit):
    stale = await _session("gone", age_minutes=30)
    live = await _session("ringing", age_minutes=30)
    young = await _session("new", age_minutes=2)
    active = await _session(
        "talking", age_minutes=90, status=VoiceSession.Status.ACTIVE
    )

    with patch.object(
        LiveKitControl,
        "existing_rooms",
        new_callable=AsyncMock,
        return_value={"ringing"},
    ):
        failed = await fail_stale_sessions()

    assert failed == 1

    assert await _statuses(stale, live, young, active) == [
        "failed",
        "initializing",
        "initializing",
        "active",
    ]

    stale = await VoiceSession.objects.aget(pk=stale.pk)
    assert stale.termination_reason == "never_started"
    assert stale.ended_at is not None


async def test_nothing_is_failed_while_livekit_cannot_be_asked(_livekit):
    stale = await _session("gone", age_minutes=30)

    with patch.object(
        LiveKitControl, "existing_rooms", side_effect=ConnectionError("down")
    ):
        assert await fail_stale_sessions() == 0

    assert await _statuses(stale) == ["initializing"]
