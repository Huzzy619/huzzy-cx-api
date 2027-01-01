"""WhatsApp voice dual-plane: credits, resolve, accept metadata."""

import hashlib
import hmac
import json
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async

from apps.billing.models import CreditLedgerEntry
from apps.billing.services.wallet.credits import top_up_credits
from apps.common.exceptions import InsufficientCreditsError, ValidationError
from apps.contact_centres.models import ChannelConnection
from apps.identity.models import OrganisationMembership
from apps.integrations.services.security.vault import store_secret
from apps.interactions.models import Interaction
from apps.telephony.models import WhatsAppVoiceConnection
from apps.telephony.services import whatsapp as wa_service
from apps.telephony.services.ingress.events import resolve_active_voice_connection
from apps.voice_agents.models import VoiceSession
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


APP_SECRET = "meta-app-secret"


@pytest.fixture(autouse=True)
def whatsapp_settings(settings):
    settings.WHATSAPP_VOICE_PLATFORM_ENABLED = True
    settings.LIVEKIT_CLOUD_PROJECT_URL = "wss://proj.livekit.cloud"
    settings.LIVEKIT_CLOUD_API_KEY = "key"
    settings.LIVEKIT_CLOUD_API_SECRET = "secret"
    settings.WHATSAPP_VOICE_CREDITS_PER_CALL = 25
    settings.RECORDINGS_CLOUD_S3_ENDPOINT = "https://storage.example.com"
    settings.META_APP_SECRET = APP_SECRET


@pytest.fixture
def control(monkeypatch) -> AsyncMock:
    control = AsyncMock()
    control.start_audio_egress.return_value = "EG_wa"
    monkeypatch.setattr(
        "apps.telephony.services.whatsapp.get_livekit_cloud_control",
        lambda: control,
    )
    monkeypatch.setattr(
        "apps.telephony.services.livekit.media_plane.MediaPlane.control",
        lambda self: control,
    )

    return control


async def _enable(organisation, *, credits: int = 0) -> None:
    organisation.metadata = {"whatsapp_voice": {"enabled": True}}
    await organisation.asave(update_fields=["metadata"])

    if credits:
        await top_up_credits(
            organisation=organisation, amount=credits, idempotency_key="wa-topup"
        )


async def _wa_row(organisation, contact_centre, *, phone_id: str = "pn_1"):
    vault = await sync_to_async(store_secret)(
        organisation=organisation,
        payload={"access_token": "meta-token", "phone_number_id": phone_id},
    )
    connection = await ChannelConnection.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        channel=ChannelConnection.Channel.WHATSAPP,
        provider="livekit_whatsapp",
        provider_account_id=phone_id,
        inbound_number="+2348000000099",
        credential_reference=vault,
    )
    return await WhatsAppVoiceConnection.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name="WA",
        whatsapp_phone_number_id=phone_id,
        display_e164="+2348000000099",
        access_token_vault_ref=vault,
        webhook_verify_token="verify",
        voice_agent_name="kora-voice-agent",
        channel_connection=connection,
        status=WhatsAppVoiceConnection.Status.ACTIVE,
    )


def _webhook_body(**call) -> bytes:
    return json.dumps({"entry": [{"changes": [{"value": {"calls": [call]}}]}]}).encode()


def _connect_call(call_id: str, **extra) -> dict:
    return {
        "id": call_id,
        "event": "connect",
        "from": "2348011111111",
        "to": "2348000000099",
        "session": {"sdp_type": "offer", "sdp": "v=0"},
        **extra,
    }


def _signature(body: bytes) -> dict[str, str]:
    digest = hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature-256": f"sha256={digest}"}


async def _post_webhook(row, body: bytes):
    return await AuthenticatedTestAsyncClient().post(
        f"/api/v1/webhooks/whatsapp/{row.id}", data=body, headers=_signature(body)
    )


async def test_connect_whatsapp_requires_org_flag(organisation, contact_centre):
    organisation.metadata = {}
    await organisation.asave(update_fields=["metadata"])

    with pytest.raises(ValidationError, match="not enabled"):
        await wa_service.connect_whatsapp(
            organisation_id=organisation.id,
            contact_centre_id=contact_centre.id,
            whatsapp_phone_number_id="pn_x",
            access_token="tok",
        )


async def test_owner_connects_a_number_once(organisation, contact_centre):
    await _enable(organisation)
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.OWNER
    )
    client = AuthenticatedTestAsyncClient()

    async def connect():
        return await client.post(
            f"/api/v1/{organisation.id}/telephony/whatsapp/connect",
            json={
                "contact_centre_id": str(contact_centre.id),
                "whatsapp_phone_number_id": "pn_new",
                "access_token": "tok",
            },
            user_id=user.pk,
            organisation_id=organisation.id,
            role=OrganisationMembership.Role.OWNER,
            membership_id=membership.pk,
        )

    first = await connect()
    assert first.status_code == 201, first.content
    assert first.json()["webhook_url"].endswith(first.json()["id"])
    row = await WhatsAppVoiceConnection.objects.aget(whatsapp_phone_number_id="pn_new")
    assert row.channel_connection_id is not None

    second = await connect()
    assert second.status_code == 400, second.content
    assert (
        await ChannelConnection.objects.filter(provider_account_id="pn_new").acount()
        == 1
    )


async def test_resolve_whatsapp_connection(organisation, contact_centre):
    await _wa_row(organisation, contact_centre, phone_id="pn_resolve")
    found = await sync_to_async(resolve_active_voice_connection)(
        provider_connection_id="pn_resolve"
    )
    assert found is not None
    assert found.channel == ChannelConnection.Channel.WHATSAPP


async def test_inbound_connect_holds_credits_and_passes_metadata(
    organisation, contact_centre, control
):
    await _enable(organisation, credits=100)
    row = await _wa_row(organisation, contact_centre, phone_id="pn_call")

    response = await _post_webhook(row, _webhook_body(**_connect_call("call_abc")))

    assert response.status_code == 200, response.content
    assert response.json() == {"accepted": 1}
    control.accept_whatsapp_call.assert_awaited_once()
    kwargs = control.accept_whatsapp_call.call_args.kwargs
    assert kwargs["agent_metadata"]["provider_connection_id"] == "pn_call"
    assert kwargs["agent_metadata"]["provider_call_id"] == "call_abc"
    assert kwargs["agent_metadata"]["channel"] == "whatsapp"
    assert kwargs["whatsapp_api_key"] == "meta-token"
    interaction = await Interaction.objects.aget(provider_call_id="call_abc")
    assert kwargs["agent_metadata"]["interaction_id"] == str(interaction.id)

    hold = await CreditLedgerEntry.objects.aget(idempotency_key="wa-hold-call_abc")
    assert hold.reason == CreditLedgerEntry.Reason.WHATSAPP_VOICE_HOLD
    assert hold.delta == -25
    session = await VoiceSession.objects.aget(room_name="wa-call_abc")
    # Nothing is recorded until the agent, per its settings, asks for it.
    assert session.egress_id == ""
    control.start_audio_egress.assert_not_awaited()
    assert session.hook_error == ""

    ended = await _post_webhook(row, _webhook_body(id="call_abc", event="terminate"))
    assert ended.status_code == 200, ended.content
    control.disconnect_whatsapp_call.assert_awaited_once()
    assert await CreditLedgerEntry.objects.filter(
        idempotency_key="wa-settle-call_abc"
    ).aexists()
    await session.arefresh_from_db()
    assert session.status == VoiceSession.Status.ENDED


async def test_business_initiated_answer_is_ignored(
    organisation, contact_centre, control
):
    await _enable(organisation)
    row = await _wa_row(organisation, contact_centre, phone_id="pn_out")
    await _post_webhook(
        row,
        _webhook_body(
            id="call_out",
            event="connect",
            session={"sdp_type": "answer", "sdp": "v=0"},
        ),
    )

    # The platform never dials on WhatsApp, so an answer is not acted on.
    control.connect_whatsapp_call.assert_not_awaited()
    control.accept_whatsapp_call.assert_not_awaited()
    assert not await CreditLedgerEntry.objects.filter(
        idempotency_key="wa-hold-call_out"
    ).aexists()


async def test_inbound_connect_releases_on_accept_failure(
    organisation, contact_centre, control
):
    await _enable(organisation, credits=100)
    row = await _wa_row(organisation, contact_centre, phone_id="pn_fail")
    control.accept_whatsapp_call.side_effect = RuntimeError("cloud down")

    with pytest.raises(RuntimeError, match="cloud down"):
        await wa_service.handle_webhook(
            connection_id=row.id,
            headers=_signature(_webhook_body(**_connect_call("call_fail"))),
            body=_webhook_body(**_connect_call("call_fail")),
        )

    assert await CreditLedgerEntry.objects.filter(
        idempotency_key="wa-release-call_fail"
    ).aexists()


async def test_inbound_connect_releases_when_recording_the_call_fails(
    organisation, contact_centre, control, monkeypatch
):
    await _enable(organisation, credits=100)
    row = await _wa_row(organisation, contact_centre, phone_id="pn_record")

    async def boom(**kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(wa_service, "_record_inbound_call", boom)
    body = _webhook_body(**_connect_call("call_record"))

    with pytest.raises(RuntimeError, match="database down"):
        await wa_service.handle_webhook(
            connection_id=row.id, headers=_signature(body), body=body
        )

    release = await CreditLedgerEntry.objects.aget(
        idempotency_key="wa-release-call_record"
    )
    assert release.delta == 25
    control.accept_whatsapp_call.assert_not_awaited()


async def test_inbound_connect_insufficient_credits(
    organisation, contact_centre, control
):
    await _enable(organisation)
    row = await _wa_row(organisation, contact_centre, phone_id="pn_broke")

    with pytest.raises(InsufficientCreditsError):
        await wa_service.handle_webhook(
            connection_id=row.id,
            headers=_signature(_webhook_body(**_connect_call("call_broke"))),
            body=_webhook_body(**_connect_call("call_broke")),
        )

    control.accept_whatsapp_call.assert_not_awaited()
    assert not await Interaction.objects.filter(provider_call_id="call_broke").aexists()


async def test_webhook_verification_challenge(organisation, contact_centre):
    row = await _wa_row(organisation, contact_centre, phone_id="pn_verify")
    client = AuthenticatedTestAsyncClient()
    path = f"/api/v1/webhooks/whatsapp/{row.id}"

    ok = await client.get(
        f"{path}?hub.mode=subscribe&hub.verify_token=verify&hub.challenge=abc"
    )
    assert ok.status_code == 200
    assert ok.content == b"abc"

    bad = await client.get(
        f"{path}?hub.mode=subscribe&hub.verify_token=nope&hub.challenge=abc"
    )
    assert bad.status_code == 403
