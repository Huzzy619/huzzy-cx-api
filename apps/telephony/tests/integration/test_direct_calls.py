"""A person calls a customer or contact themselves, with no AI on the line."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from django.conf import settings
from django.test import override_settings
from django.utils import timezone

from apps.agents.presence import PresenceStatus, get_presence, set_presence
from apps.common.outbox import OutboxEvent
from apps.identity.models import OrganisationMembership
from apps.interactions.analytics.metrics import figures
from apps.interactions.models import CallTranscript, Interaction
from apps.interactions.services.transcripts.human_transcript import (
    REPORTED,
    awaiting_human_transcript,
)
from apps.telephony.models import InboundDid, SipTrunk
from apps.telephony.ports import CanonicalVoiceEvent
from apps.telephony.services.direct_calls.calls import ReportCallOutcomeService
from apps.telephony.services.ingress.livekit import ingest_livekit_events
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.events import (
    issue_session_worker_credential,
    record_voice_session_event,
)
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Role = OrganisationMembership.Role
_SERVICES = "apps.telephony.services"


@pytest.fixture(autouse=True)
def _media():
    """The media server's edges: everything else in these tests is real."""

    with (
        override_settings(
            LIVEKIT_URL="ws://media.test",
            LIVEKIT_PUBLIC_URL="ws://media.test",
            LIVEKIT_API_KEY="devkey",
            LIVEKIT_API_SECRET="secret_dev_key_koracx_32chars_min",
        ),
        patch(
            f"{_SERVICES}.livekit.control.LiveKitControl.create_agent_dispatch",
            new_callable=AsyncMock,
        ) as dispatch,
        patch(
            f"{_SERVICES}.direct_calls.calls.hang_up_call", new_callable=AsyncMock
        ) as hang_up,
        patch(
            f"{_SERVICES}.direct_calls.calls.start_session_recording",
            new_callable=AsyncMock,
            return_value={"egress_id": "EG_1"},
        ) as record,
        patch(
            "apps.voice_agents.services.sessions.events._after_hangup",
            new_callable=AsyncMock,
        ),
    ):
        yield SimpleNamespace(dispatch=dispatch, hang_up=hang_up, record=record)


async def _workspace(role=Role.AGENT, *, desk=False):
    organisation = await factories.OrganisationFactory.create()
    connection = await factories.ChannelConnectionFactory.create(
        organisation=organisation
    )
    trunk = await SipTrunk.objects.acreate(
        organisation=organisation,
        contact_centre=connection.contact_centre,
        name="Main line",
        livekit_outbound_trunk_id="ST_out",
    )

    number = await InboundDid.objects.acreate(
        organisation=organisation,
        trunk=trunk,
        channel_connection=connection,
        e164=f"+23470{uuid4().int % 10**8:08d}",
    )

    user = await factories.UserFactory.create(full_name="Ada Obi")
    member = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    profile = None

    if desk:
        profile = await factories.AgentProfileFactory.create(
            organisation=organisation, membership=member
        )

    customer = await factories.CustomerFactory.create(
        organisation=organisation, display_name="Bola"
    )
    phone = await factories.CustomerIdentifierFactory.create(
        organisation=organisation, customer=customer, normalized_value="+2348031234567"
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method, path="", *, as_member=member, **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}/direct-calls{path}",
            user_id=as_member.user_id,
            organisation_id=organisation.id,
            role=as_member.role,
            membership_id=as_member.pk,
            **params,
        )

    return SimpleNamespace(
        organisation=organisation,
        number=number,
        user=user,
        profile=profile,
        customer=customer,
        phone=phone,
        call=call,
    )


def _to_customer(ws, **extra) -> dict:
    return {
        "request_id": str(uuid4()),
        "from_number_id": str(ws.number.id),
        "customer_id": str(ws.customer.id),
        "phone_id": str(ws.phone.id),
        **extra,
    }


async def _started(ws) -> tuple[Interaction, VoiceSession]:
    response = await ws.call("POST", json=_to_customer(ws))
    assert response.status_code == 201, response.content
    interaction = await Interaction.objects.aget(pk=response.json()["id"])

    return interaction, await VoiceSession.objects.aget(interaction=interaction)


async def _report(session, outcome) -> None:
    await ReportCallOutcomeService(session=session, outcome=outcome).process()


async def _said(session, *turns) -> None:
    await record_voice_session_event(
        session=session,
        event_type=REPORTED,
        source_event_id=f"human-report:{session.id}",
        payload={
            "history": [
                {"type": "message", "role": role, "content": [text]}
                for role, text in turns
            ]
        },
    )


async def test_options_mask_a_customers_number_and_list_ours():
    ws = await _workspace()

    body = (
        await ws.call("GET", "/options", query_params={"customer_id": ws.customer.id})
    ).json()

    assert body["name"] == "Bola"
    assert "+2348031234567" not in str(body)
    assert body["phones"][0]["blocked_reason"] == ""
    assert [row["number"] for row in body["from_numbers"]] == [ws.number.e164]


async def test_starting_a_call_asks_the_worker_to_dial(_media):
    ws = await _workspace(desk=True)

    interaction, session = await _started(ws)

    assert interaction.status == Interaction.Status.RINGING
    assert interaction.direction == Interaction.Direction.OUTBOUND
    assert interaction.customer_id == ws.customer.id
    assert interaction.assigned_user_id == ws.user.id
    assert interaction.assigned_agent_id == ws.profile.id
    assert session.voice_agent_version_id is None
    sent = _media.dispatch.await_args.kwargs
    assert sent["room_name"] == session.room_name
    assert sent["metadata"]["mode"] == "person_call"

    assert sent["metadata"]["dial"] == {
        "caller_identity": f"softphone-{ws.profile.id}",
        "phone_number": "+2348031234567",
        "from_number": ws.number.e164,
        "trunk_id": "ST_out",
    }

    # The worker can act for the session although no AI agent is on it.
    assert await issue_session_worker_credential(
        session_id=session.id, principal=None, room_name=session.room_name
    )


async def test_pressing_call_twice_opens_one_call(_media):
    ws = await _workspace()
    payload = _to_customer(ws)

    first = await ws.call("POST", json=payload)
    again = await ws.call("POST", json=payload)

    assert first.json()["id"] == again.json()["id"]
    assert _media.dispatch.await_count == 1
    second_call = await ws.call("POST", json=_to_customer(ws))
    assert second_call.status_code >= 400
    assert "already on a call" in second_call.json()["message"]


async def test_a_campaign_contact_can_be_called_without_using_an_attempt():
    ws = await _workspace(role=Role.OWNER)
    contact = await factories.CampaignContactFactory.create(
        organisation=ws.organisation,
        phone_number="+2348037654321",
        attributes={"name": "Chidi"},
    )

    response = await ws.call(
        "POST",
        json={
            "request_id": str(uuid4()),
            "from_number_id": str(ws.number.id),
            "contact_id": str(contact.id),
        },
    )

    assert response.status_code == 201, response.content
    interaction = await Interaction.objects.aget(pk=response.json()["id"])
    assert interaction.metadata["campaign_contact_id"] == str(contact.id)
    assert interaction.metadata["name"] == "Chidi"
    before = (contact.status, contact.attempt_count)
    await contact.arefresh_from_db()
    assert (contact.status, contact.attempt_count) == before


async def test_a_blocked_number_is_refused_with_the_reason(_media):
    ws = await _workspace()
    await factories.SuppressionEntryFactory.create(
        organisation=ws.organisation, phone_number="+2348031234567"
    )

    response = await ws.call("POST", json=_to_customer(ws))

    assert response.status_code == 400
    assert "do-not-call" in response.json()["message"]
    _media.dispatch.assert_not_awaited()
    assert not await Interaction.objects.filter(organisation=ws.organisation).aexists()


async def test_another_workspaces_customer_cannot_be_called():
    ws = await _workspace()
    other = await factories.CustomerFactory.create()

    response = await ws.call("POST", json=_to_customer(ws, customer_id=str(other.id)))

    assert response.status_code == 404


async def test_a_colleague_cannot_open_or_end_the_call():
    ws = await _workspace()
    interaction, _ = await _started(ws)
    colleague = await factories.MembershipFactory.create(organisation=ws.organisation)

    for method, path in (("GET", ""), ("POST", "/end")):
        response = await ws.call(
            method, f"/{interaction.id}{path}", as_member=colleague
        )
        assert response.status_code == 404


async def test_an_answered_call_goes_through_the_post_call_steps(_media):
    ws = await _workspace(desk=True)
    interaction, session = await _started(ws)

    await _report(session, "answered")
    await interaction.arefresh_from_db()
    assert interaction.status == Interaction.Status.IN_PROGRESS
    assert interaction.answered_at is not None
    _media.record.assert_awaited_once()

    await _report(session, "ended")
    await interaction.arefresh_from_db()
    assert interaction.status == Interaction.Status.WRAP_UP
    assert await OutboxEvent.objects.filter(
        aggregate_id=interaction.id, event_type="interaction.wrap_up"
    ).aexists()

    # Post-call work holds until what was said has arrived.
    assert await awaiting_human_transcript(interaction)
    await _said(session, ("agent", "Hello, it's Ada."), ("user", "Hi Ada."))
    assert not await awaiting_human_transcript(interaction)
    transcript = await CallTranscript.objects.aget(interaction=interaction)
    assert transcript.word_count > 0

    done = await ws.call(
        "POST", f"/{interaction.id}/wrap-up", json={"code": "resolved", "notes": "ok"}
    )
    assert done.status_code == 200, done.content
    assert done.json()["stage"] == "ended"


@pytest.mark.parametrize("outcome", ["busy", "no_answer", "failed", "cancelled"])
async def test_an_unanswered_call_is_kept_but_not_graded(outcome, _media):
    ws = await _workspace()
    interaction, session = await _started(ws)

    await _report(session, outcome)
    await _report(session, "answered")  # Too late to matter.

    shown = (await ws.call("GET", f"/{interaction.id}")).json()
    assert shown["stage"] == outcome
    assert shown["token"] == ""
    _media.record.assert_not_awaited()
    assert not await OutboxEvent.objects.filter(
        aggregate_id=interaction.id,
        event_type__in=["interaction.wrap_up", "interaction.completed"],
    ).aexists()


async def test_ending_cancels_while_ringing_and_hangs_up_when_live(_media):
    ws = await _workspace()
    ringing, _ = await _started(ws)
    cancelled = await ws.call("POST", f"/{ringing.id}/end")
    assert cancelled.json()["stage"] == "cancelled"

    live, session = await _started(ws)
    await _report(session, "answered")
    ended = await ws.call("POST", f"/{live.id}/end")
    assert ended.json()["stage"] == "wrap_up"
    assert _media.hang_up.await_count == 2


async def test_the_worker_being_down_fails_the_call_clearly(_media):
    ws = await _workspace()
    _media.dispatch.side_effect = RuntimeError("no worker")

    response = await ws.call("POST", json=_to_customer(ws))

    assert response.status_code == 503
    assert "couldn’t place the call" in response.json()["message"]
    assert (await ws.call("GET", "/active")).json() == {"call": None}


async def test_a_call_the_worker_never_picked_up_does_not_block_the_next():
    ws = await _workspace()
    stuck, _ = await _started(ws)
    await Interaction.objects.filter(pk=stuck.pk).aupdate(
        started_at=timezone.now() - timedelta(minutes=3)
    )

    next_call = await ws.call("POST", json=_to_customer(ws))

    assert next_call.status_code == 201, next_call.content
    assert (await ws.call("GET", f"/{stuck.id}")).json()["stage"] == "failed"


async def test_the_worker_gets_a_credential_without_an_ai_agent():
    ws = await _workspace()
    _, session = await _started(ws)
    client = AuthenticatedTestAsyncClient()

    issued = await client.post(
        "/api/v1/internal/voice/credentials",
        json={"voice_session_id": str(session.id), "room_name": session.room_name},
        token=settings.VOICE_WORKER_TOKEN,
    )

    assert issued.status_code in (200, 201), issued.content

    reported = await client.post(
        f"/api/v1/{ws.organisation.id}/internal/voice/sessions/{session.id}/call-outcome",
        json={"outcome": "busy"},
        token=issued.json()["token"],
    )

    assert reported.status_code == 202, reported.content


async def test_a_reload_finds_the_call_again():
    ws = await _workspace()
    interaction, _ = await _started(ws)

    active = (await ws.call("GET", "/active")).json()["call"]

    assert active["id"] == str(interaction.id)
    assert active["stage"] == "ringing"
    assert active["token"]


async def test_no_offers_arrive_during_a_direct_call():
    ws = await _workspace(desk=True)
    key = {"organisation_id": ws.organisation.id, "agent_id": ws.profile.id}
    await set_presence(**key, status=PresenceStatus.AVAILABLE)

    _, session = await _started(ws)
    assert await get_presence(**key) is PresenceStatus.BUSY

    await _report(session, "no_answer")
    assert await get_presence(**key) is PresenceStatus.AVAILABLE


def _webhook(session, event) -> CanonicalVoiceEvent:
    return CanonicalVoiceEvent(
        provider_connection_id="",
        event_type="call.ended",
        provider_event_id=f"{event}-{session.id}",
        provider_call_id="",
        room_name=session.room_name,
        from_number="",
        to_number="",
        occurred_at=None,
        raw_event={"event": event},
    )


async def test_only_the_room_closing_ends_a_ringing_call():
    ws = await _workspace()
    interaction, session = await _started(ws)

    await ingest_livekit_events(events=[_webhook(session, "participant_left")])
    await interaction.arefresh_from_db()
    assert interaction.status == Interaction.Status.RINGING

    await ingest_livekit_events(events=[_webhook(session, "room_finished")])
    await interaction.arefresh_from_db()
    assert interaction.status == Interaction.Status.FAILED


async def test_direct_calls_count_but_do_not_change_ai_rates():
    def row(origin=None, outcome=None):
        return Interaction(
            id=uuid4(),
            status=Interaction.Status.COMPLETED,
            metadata={"origin": origin, "ai_outcome": outcome},
        )

    ai, direct = row(outcome="resolved"), row(origin="direct_call")

    result = figures([ai, direct], set(), {})

    assert result["conversations"] == 2
    assert result["ai_resolved_rate"] == 100.0
