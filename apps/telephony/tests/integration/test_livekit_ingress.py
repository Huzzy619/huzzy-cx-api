"""Inbound LiveKit webhook and DID binding."""

import base64
import hashlib
import hmac
import json
import time

import pytest
from django.core.cache import cache

from apps.common.outbox import OutboxEvent
from apps.contact_centres.models import ChannelConnection
from apps.identity.models import OrganisationMembership
from apps.interactions.models import Interaction
from apps.telephony.models import InboundDid, SipTrunk
from apps.voice_agents.models import VoiceSession
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration

API_KEY = "lk-key"
API_SECRET = "lk-secret-at-least-32-characters"
WEBHOOK = "/api/v1/webhooks/telephony/livekit"
DID = "+2348000000000"
CALLER = "+2348011111111"
ROOM = "call-+2348011111111_abc"
CALL_ID = "sip-call-1"


class RecordingControl:
    def __init__(self) -> None:
        self.metadata: list[tuple[str, dict]] = []
        self.egress: list[tuple[str, str]] = []
        self.dispatches: list[tuple[str, str, dict]] = []

    async def set_room_metadata(self, *, room_name: str, metadata: dict) -> None:
        self.metadata.append((room_name, metadata))

    async def create_agent_dispatch(
        self, *, room_name: str, agent_name: str, metadata: dict
    ) -> None:
        self.dispatches.append((room_name, agent_name, metadata))

    async def start_audio_egress(
        self, *, room_name: str, interaction_id: str, s3_endpoint: str
    ) -> str:
        self.egress.append((room_name, interaction_id))
        return "EG_test"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _token(body: bytes, *, secret: str = API_SECRET) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())

    payload = _b64url(
        json.dumps(
            {
                "iss": API_KEY,
                "exp": int(time.time()) + 300,
                "sha256": base64.b64encode(hashlib.sha256(body).digest()).decode(),
            }
        ).encode()
    )

    signing_input = f"{header}.{payload}".encode()
    signature = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()

    return f"{header}.{payload}.{_b64url(signature)}"


def _body(*, event: str, kind: str | None, event_id: str, room: str = ROOM) -> bytes:
    participant: dict = {
        "sid": "PA_1",
        "attributes": {
            "sip.callID": CALL_ID,
            "sip.trunkID": "ST_1",
            "sip.phoneNumber": CALLER,
            "sip.trunkPhoneNumber": DID,
        },
    }

    if kind is not None:
        participant["kind"] = kind

    return json.dumps(
        {
            "id": event_id,
            "event": event,
            "createdAt": 1_700_000_000,
            "room": {"name": room, "sid": "RM_1"},
            "participant": participant,
        }
    ).encode()


async def _post(
    body: bytes, *, secret: str = API_SECRET, authorization: str | None = None
):
    headers = {"Content-Type": "application/webhook+json"}

    if authorization is None:
        headers["Authorization"] = f"Bearer {_token(body, secret=secret)}"
    elif authorization:
        headers["Authorization"] = authorization

    return await AuthenticatedTestAsyncClient().post(
        WEBHOOK, data=body, headers=headers
    )


async def _did(organisation, contact_centre, e164: str = DID) -> InboundDid:
    trunk = await SipTrunk.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name=f"trunk-{e164}",
        livekit_trunk_id="ST_1",
        livekit_dispatch_rule_id="SDR_1",
    )

    connection = await ChannelConnection.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        channel=ChannelConnection.Channel.VOICE,
        provider="livekit",
        provider_account_id=str(trunk.id),
        inbound_number=e164,
        credential_reference="",
    )
    return await InboundDid.objects.acreate(
        organisation=organisation,
        trunk=trunk,
        e164=e164,
        channel_connection=connection,
    )


@pytest.fixture
def livekit_settings(settings, monkeypatch):
    settings.AWS_S3_ENDPOINT_URL = "http://storage.test:9000"
    # Recording picks the session's media plane rather than the ingress client.
    monkeypatch.setattr(
        "apps.telephony.services.livekit.media_plane.MediaPlane.control",
        lambda self: RecordingControl(),
    )
    settings.LIVEKIT_API_KEY = API_KEY
    settings.LIVEKIT_API_SECRET = API_SECRET
    cache.clear()


@pytest.mark.django_db
async def test_replay_webhook_does_not_duplicate(
    livekit_settings, organisation, contact_centre, monkeypatch
):
    await _did(organisation, contact_centre)
    monkeypatch.setattr(
        "apps.telephony.services.ingress.livekit.get_livekit_control",
        lambda: RecordingControl(),
    )
    body = _body(event="participant_joined", kind="SIP", event_id="evt-1")

    first = await _post(body)
    second = await _post(body)

    assert first.status_code == 200, first.content
    assert second.status_code == 200, second.content
    assert second.json()["duplicates"] == 1
    assert await Interaction.objects.filter(provider_call_id=CALL_ID).acount() == 1
    interaction = await Interaction.objects.aget(provider_call_id=CALL_ID)
    assert interaction.status == Interaction.Status.INITIATED

    assert (
        await OutboxEvent.objects.filter(
            aggregate_id=interaction.id, event_type="interaction.initiated"
        ).acount()
        == 1
    )


@pytest.mark.django_db
async def test_unknown_did_is_rejected(livekit_settings, organisation, contact_centre):
    body = _body(event="participant_joined", kind="SIP", event_id="evt-unknown")
    response = await _post(body)
    assert response.status_code == 404
    assert await Interaction.objects.filter(provider_call_id=CALL_ID).acount() == 0


@pytest.mark.django_db
async def test_failed_ingest_releases_the_event_for_retry(
    livekit_settings, organisation, contact_centre, monkeypatch
):
    body = _body(event="participant_joined", kind="SIP", event_id="evt-retry")
    assert (await _post(body)).status_code == 404

    await _did(organisation, contact_centre)
    monkeypatch.setattr(
        "apps.telephony.services.ingress.livekit.get_livekit_control",
        lambda: RecordingControl(),
    )
    retried = await _post(body)
    assert retried.status_code == 200, retried.content
    assert retried.json()["accepted"] == 1


@pytest.mark.django_db
async def test_room_name_matches_webhook_and_metadata_carries_interaction(
    livekit_settings, organisation, contact_centre, monkeypatch
):
    await _did(organisation, contact_centre)
    control = RecordingControl()
    monkeypatch.setattr(
        "apps.telephony.services.ingress.livekit.get_livekit_control",
        lambda: control,
    )
    body = _body(event="participant_joined", kind="SIP", event_id="evt-room")
    response = await _post(body)
    assert response.status_code == 200, response.content

    session = await VoiceSession.objects.select_related("interaction").aget(
        room_name=ROOM
    )
    assert session.noise_cancellation == "BVCTelephony"
    assert session.egress_id == ""  # the agent starts recording, if enabled
    assert session.hook_error == ""
    assert session.voice_agent_version_id is None
    room_name, metadata = control.metadata[0]
    assert room_name == ROOM
    assert metadata["interaction_id"] == str(session.interaction_id)
    assert metadata["correlation_id"] == str(session.interaction.correlation_id)
    assert metadata["provider_call_id"] == CALL_ID
    # The SIP dispatch rule brings the agent, not this webhook.
    assert control.dispatches == []


@pytest.mark.django_db
async def test_livekit_failures_are_recorded_not_raised(
    livekit_settings, organisation, contact_centre, monkeypatch
):
    class FailingControl(RecordingControl):
        async def set_room_metadata(self, **kwargs) -> None:
            raise RuntimeError("metadata down")

    await _did(organisation, contact_centre)
    monkeypatch.setattr(
        "apps.telephony.services.ingress.livekit.get_livekit_control",
        lambda: FailingControl(),
    )
    body = _body(event="participant_joined", kind="SIP", event_id="evt-hook")
    response = await _post(body)

    assert response.status_code == 200, response.content
    session = await VoiceSession.objects.aget(room_name=ROOM)
    assert "metadata: metadata down" in session.hook_error
    assert session.egress_id == ""  # the agent starts recording, if enabled


@pytest.mark.django_db
async def test_non_sip_participant_creates_nothing(
    livekit_settings, organisation, contact_centre
):
    await _did(organisation, contact_centre)
    body = _body(event="participant_joined", kind="AGENT", event_id="evt-agent")
    response = await _post(body)
    assert response.status_code == 200, response.content
    assert response.json()["accepted"] == 0
    assert await Interaction.objects.filter(provider_call_id=CALL_ID).acount() == 0


@pytest.mark.django_db
async def test_bad_signature_is_rejected(livekit_settings):
    body = _body(event="participant_joined", kind="SIP", event_id="evt-bad")
    missing = await _post(body, authorization="")
    wrong = await _post(body, secret="not-the-secret")
    assert missing.status_code == 401
    assert wrong.status_code == 401


@pytest.mark.django_db
async def test_cross_org_trunk_cannot_bind_foreign_did():
    owner = await factories.OrganisationFactory.create()
    other = await factories.OrganisationFactory.create()
    owner_centre = await factories.ContactCentreFactory.create(organisation=owner)
    other_centre = await factories.ContactCentreFactory.create(organisation=other)
    await _did(owner, owner_centre, e164=DID)

    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=other,
        user=user,
        role=OrganisationMembership.Role.ADMIN,
    )

    trunk = await SipTrunk.objects.acreate(
        organisation=other,
        contact_centre=other_centre,
        name="other-trunk",
    )

    response = await AuthenticatedTestAsyncClient().post(
        f"/api/v1/{other.id}/telephony/trunks/{trunk.id}/dids",
        json={"e164": DID},
        user_id=user.pk,
        organisation_id=other.id,
        role=OrganisationMembership.Role.ADMIN,
        membership_id=membership.pk,
    )

    assert response.status_code == 409, response.content
    assert (await InboundDid.objects.aget(e164=DID)).organisation_id == owner.id
