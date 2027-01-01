"""Inbound SIP: the dispatch rule brings the agent, whoever reports the call first."""

# `livekit_settings` is a pytest fixture imported from another module: importing it
# registers it, and naming it as a parameter requests it.
# ruff: noqa: F401, F811

import asyncio
from io import StringIO

import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command

from apps.common.exceptions import NotFoundError
from apps.interactions.models import Interaction
from apps.telephony.models import SipTrunk
from apps.telephony.services.livekit.control import sip_dispatch_rule
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.sip import initialize_sip_session
from testkit import factories

from .test_livekit_ingress import (
    CALL_ID,
    CALLER,
    DID,
    ROOM,
    RecordingControl,
    _body,
    _did,
    _post,
    livekit_settings,
)

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def control(monkeypatch):
    control = RecordingControl()
    monkeypatch.setattr(
        "apps.telephony.services.ingress.livekit.get_livekit_control", lambda: control
    )
    return control


async def _publish_agent(organisation, contact_centre, did):
    version = await factories.VoiceAgentVersionFactory.create(
        voice_agent=await factories.VoiceAgentFactory.create(
            organisation=organisation, contact_centre=contact_centre
        ),
        status="published",
        config={"greeting": "Hello", "tools": []},
    )

    did.voice_agent_version = version
    await did.asave(update_fields=["voice_agent_version"])

    return version


def _worker_reports(room=ROOM, trunk_number=DID, trunk_id="ST_1", call_id=CALL_ID):
    return initialize_sip_session(
        room_name=room,
        call_id=call_id,
        trunk_id=trunk_id,
        trunk_phone_number=trunk_number,
        from_number=CALLER,
    )


def test_dispatch_rule_names_the_agent(settings):
    rule = sip_dispatch_rule(name="Main-dispatch", trunk_ids=["ST_1"])
    (agent,) = rule.room_config.agents
    assert agent.agent_name == settings.VOICE_AGENT_NAME
    assert '"source":"sip_rule"' in agent.metadata
    assert list(rule.trunk_ids) == ["ST_1"]
    assert rule.rule.dispatch_rule_individual.room_prefix == "call-"


async def _assert_one_call(control):
    assert await Interaction.objects.filter(provider_call_id=CALL_ID).acount() == 1
    assert await VoiceSession.objects.filter(room_name=ROOM).acount() == 1
    # The rule dispatches; a second dispatch would put two agents on the call.
    assert control.dispatches == []
    assert len(control.metadata) == 1
    assert len(control.egress) <= 1


async def test_worker_alone_opens_the_call_when_the_webhook_never_arrives(
    livekit_settings,
    organisation,
    contact_centre,
    control,
):
    did = await _did(organisation, contact_centre)
    await _publish_agent(organisation, contact_centre, did)

    session = await _worker_reports()

    assert session.interaction.from_number == CALLER
    assert session.voice_agent_version_id == did.voice_agent_version_id
    await _assert_one_call(control)


async def test_webhook_then_worker_is_one_call(
    livekit_settings,
    organisation,
    contact_centre,
    control,
):
    did = await _did(organisation, contact_centre)
    await _publish_agent(organisation, contact_centre, did)

    body = _body(event="participant_joined", kind="SIP", event_id="evt-first")
    assert (await _post(body)).status_code == 200
    await _worker_reports()

    await _assert_one_call(control)


async def test_worker_then_late_duplicate_webhooks_is_one_call(
    livekit_settings,
    organisation,
    contact_centre,
    control,
):
    did = await _did(organisation, contact_centre)
    await _publish_agent(organisation, contact_centre, did)

    await _worker_reports()

    for event_id in ("evt-late", "evt-late"):
        body = _body(event="participant_joined", kind="SIP", event_id=event_id)
        assert (await _post(body)).status_code == 200

    await _assert_one_call(control)


async def test_simultaneous_webhook_and_worker_is_one_call(
    livekit_settings,
    organisation,
    contact_centre,
    control,
):
    did = await _did(organisation, contact_centre)
    await _publish_agent(organisation, contact_centre, did)
    body = _body(event="participant_joined", kind="SIP", event_id="evt-race")

    await asyncio.gather(_worker_reports(), _post(body))

    await _assert_one_call(control)


async def test_second_number_on_a_shared_trunk_keeps_its_own_connection(
    livekit_settings,
    organisation,
    contact_centre,
    control,
):
    first = await _did(organisation, contact_centre)
    await _publish_agent(organisation, contact_centre, first)
    second = await _did(organisation, contact_centre, e164="+2348000000099")
    await _publish_agent(organisation, contact_centre, second)

    # After activation every number on a trunk shares one provider account id.
    from apps.contact_centres.models import ChannelConnection

    await ChannelConnection.objects.filter(organisation=organisation).aupdate(
        provider_account_id="ST_1"
    )

    session = await _worker_reports(trunk_number="+2348000000099")

    interaction = session.interaction
    assert interaction.channel_connection_id == second.channel_connection_id
    assert await Interaction.objects.filter(provider_call_id=CALL_ID).acount() == 1


@pytest.mark.parametrize(
    "report",
    [{"trunk_number": "+15550000000"}, {"trunk_id": "ST_someone_else"}],
)
async def test_unknown_number_or_trunk_is_refused(
    livekit_settings,
    organisation,
    contact_centre,
    control,
    report,
):
    did = await _did(organisation, contact_centre)
    await _publish_agent(organisation, contact_centre, did)

    with pytest.raises(NotFoundError):
        await _worker_reports(**report)

    assert await Interaction.objects.acount() == 0


class _AdminControl:
    def __init__(self):
        self.rules: list = []
        self.trunks: list = []

    async def update_dispatch_rule(self, rule_id, *, name, trunk_ids):
        self.rules.append((rule_id, name, trunk_ids))

    async def set_inbound_allowed_addresses(self, trunk_id, addresses):
        self.trunks.append((trunk_id, addresses))


async def _reprovision(monkeypatch, *args):
    admin = _AdminControl()
    monkeypatch.setattr(
        "apps.telephony.management.commands.reprovision_sip_dispatch."
        "get_livekit_control",
        lambda: admin,
    )

    out = StringIO()
    await sync_to_async(call_command)("reprovision_sip_dispatch", *args, stdout=out)

    return admin, out.getvalue()


async def _existing_trunk(organisation, contact_centre, **extra):
    return await SipTrunk.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        livekit_trunk_id="ST_old",
        livekit_dispatch_rule_id="SDR_old",
        status=SipTrunk.Status.ACTIVE,
        **{"name": "Old", **extra},
    )


async def test_reprovision_dry_run_changes_nothing(
    organisation, contact_centre, monkeypatch
):
    await _existing_trunk(organisation, contact_centre, provider="twilio")
    admin, output = await _reprovision(monkeypatch, "--dry-run")
    assert admin.rules == [] and admin.trunks == []
    assert "SDR_old" in output and "dry run" in output.lower()


async def test_reprovision_updates_rules_and_restricts_twilio_trunks(
    organisation, contact_centre, monkeypatch, settings
):
    settings.TWILIO_SIP_SIGNALLING_CIDRS = ["54.172.60.0/30"]
    twilio = await _existing_trunk(organisation, contact_centre, provider="twilio")

    admin, _ = await _reprovision(monkeypatch)

    assert admin.rules == [("SDR_old", "Old-dispatch", ["ST_old"])]
    assert admin.trunks == [("ST_old", ["54.172.60.0/30"])]
    await twilio.arefresh_from_db()
    assert twilio.allowed_addresses == ["54.172.60.0/30"]


async def test_reprovision_reports_open_trunks(
    organisation, contact_centre, monkeypatch
):
    await _existing_trunk(organisation, contact_centre, name="Wide open")
    admin, output = await _reprovision(monkeypatch)
    assert admin.trunks == []
    assert "Wide open" in output and "no allowed addresses" in output
