"""SIP trunk provisioning: rows around LiveKit and Twilio calls."""

import httpx
import pytest
import respx
from asgiref.sync import async_to_sync

from apps.common.exceptions import ValidationError
from apps.contact_centres.models import ChannelConnection
from apps.identity.models import OrganisationMembership
from apps.telephony.models import InboundDid, SipTrunk
from apps.telephony.providers.twilio_trunking import TwilioTrunkingClient
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

DID = "+2348000000001"
SECOND_DID = "+2348000000002"


class FakeControl:
    def __init__(self, *, fail: str = "") -> None:
        self.fail = fail
        self.inbound: list[dict] = []
        self.updates: list[dict] = []
        self.outbound: list[dict] = []
        self.removed: list[dict] = []

    async def provision_inbound(self, **kwargs) -> tuple[str, str]:
        if self.fail == "provision_inbound":
            raise RuntimeError("livekit down")

        self.inbound.append(kwargs)
        return f"ST_{len(self.inbound)}", f"SDR_{len(self.inbound)}"

    async def add_inbound_number(self, **kwargs) -> None:
        if self.fail == "add_inbound_number":
            raise RuntimeError("livekit down")
        self.updates.append(kwargs)

    async def create_outbound_trunk(self, **kwargs) -> str:
        if self.fail == "create_outbound_trunk":
            raise RuntimeError("bad address")

        self.outbound.append(kwargs)
        return "ST_out"

    async def remove_sip(self, *, rule_id: str, trunk_ids: list[str]) -> None:
        if self.fail == "remove_sip":
            raise RuntimeError("livekit down")
        self.removed.append({"rule_id": rule_id, "trunk_ids": trunk_ids})


class FakeTwilio:
    calls: list[str] = []

    def __init__(self, *, account_sid: str, auth_token: str) -> None:
        self.account_sid = account_sid

    async def list_incoming_numbers(self) -> list[dict[str, str]]:
        return [{"sid": "PN1", "e164": DID, "friendly_name": "main"}]

    async def create_trunk(self, **kwargs) -> dict:
        self.calls.append("create_trunk")
        return {"sid": "TK1", "domain_name": "kora.pstn.twilio.com"}

    async def create_origination_url(self, **kwargs) -> dict:
        self.calls.append("origination")
        return {}

    async def create_credential_list(self, **kwargs) -> dict:
        return {"sid": "CL1"}

    async def create_credential(self, **kwargs) -> dict:
        return {}

    async def associate_credential_list(self, **kwargs) -> dict:
        return {}

    async def associate_phone_number(self, **kwargs) -> dict:
        self.calls.append(f"number:{kwargs['phone_number_sid']}")
        return {}

    async def delete_trunk(self, *, trunk_sid: str) -> None:
        self.calls.append(f"delete_trunk:{trunk_sid}")

    async def delete_credential_list(self, *, credential_list_sid: str) -> None:
        self.calls.append(f"delete_list:{credential_list_sid}")


@pytest.fixture
def owner(organisation):
    user = async_to_sync(factories.UserFactory.create)()
    membership = async_to_sync(factories.MembershipFactory.create)(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.OWNER,
    )

    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str, **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}/telephony{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=OrganisationMembership.Role.OWNER,
            membership_id=membership.pk,
            **params,
        )

    return call


def _use_control(monkeypatch, control: FakeControl) -> FakeControl:
    monkeypatch.setattr(
        "apps.telephony.services.setup.provision.get_livekit_control", lambda: control
    )
    return control


async def test_create_trunk_records_livekit_ids(owner, contact_centre, monkeypatch):
    control = _use_control(monkeypatch, FakeControl())

    response = await owner(
        "POST",
        "/trunks",
        json={
            "contact_centre_id": str(contact_centre.id),
            "name": "Main",
            "numbers": [DID],
            "allowed_addresses": ["10.0.0.1"],
        },
    )

    assert response.status_code == 201, response.content
    body = response.json()
    trunk = await SipTrunk.objects.aget(pk=body["id"])
    assert (trunk.livekit_trunk_id, trunk.livekit_dispatch_rule_id) == ("ST_1", "SDR_1")
    # The response names no media server and carries none of its ids.
    assert body["provider"] == "sip"
    assert not [key for key in body if "livekit" in key]
    assert body["dids"] == [DID]
    assert control.inbound[0]["numbers"] == [DID]
    did = await InboundDid.objects.select_related("channel_connection").aget(e164=DID)
    assert did.channel_connection.provider_account_id == "ST_1"

    listed = await owner("GET", "/trunks")
    assert listed.status_code == 200, listed.content
    assert listed.json()["items"][0]["dids"] == [DID]


async def test_livekit_rejection_disables_the_trunk(owner, contact_centre, monkeypatch):
    _use_control(monkeypatch, FakeControl(fail="provision_inbound"))

    response = await owner(
        "POST",
        "/trunks",
        json={
            "contact_centre_id": str(contact_centre.id),
            "name": "Main",
            "numbers": [DID],
            "allowed_addresses": ["10.0.0.1"],
        },
    )

    assert response.status_code == 400, response.content
    trunk = await SipTrunk.objects.aget(name="Main")
    assert trunk.status == SipTrunk.Status.DISABLED
    assert trunk.livekit_trunk_id == ""


async def test_failed_livekit_update_unbinds_the_new_did(
    owner, organisation, contact_centre, monkeypatch
):
    _use_control(monkeypatch, FakeControl(fail="add_inbound_number"))

    trunk = await SipTrunk.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name="Bound",
        livekit_trunk_id="ST_9",
    )

    response = await owner(
        "POST", f"/trunks/{trunk.id}/dids", json={"e164": SECOND_DID}
    )

    assert response.status_code == 400, response.content
    assert not await InboundDid.objects.filter(e164=SECOND_DID).aexists()
    assert not await ChannelConnection.objects.filter(
        inbound_number=SECOND_DID
    ).aexists()


async def test_bind_did_updates_livekit_with_every_number(
    owner, organisation, contact_centre, monkeypatch
):
    control = _use_control(monkeypatch, FakeControl())

    trunk = await SipTrunk.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name="Bound",
        livekit_trunk_id="ST_9",
    )

    first = await owner("POST", f"/trunks/{trunk.id}/dids", json={"e164": DID})
    second = await owner("POST", f"/trunks/{trunk.id}/dids", json={"e164": SECOND_DID})

    assert first.status_code == 201, first.content
    assert second.status_code == 201, second.content
    assert sorted(control.updates[-1]["numbers"]) == [DID, SECOND_DID]


async def test_connect_twilio_wires_both_trunks(
    owner, contact_centre, monkeypatch, settings
):
    settings.LIVEKIT_SIP_URI = "sip:kora.sip.livekit.cloud"
    control = _use_control(monkeypatch, FakeControl())
    FakeTwilio.calls = []
    monkeypatch.setattr(
        "apps.telephony.services.setup.provision.TwilioTrunkingClient", FakeTwilio
    )

    response = await owner(
        "POST",
        "/twilio/connect",
        json={
            "contact_centre_id": str(contact_centre.id),
            "account_sid": "AC123",
            "auth_token": "tok",
        },
    )

    assert response.status_code == 201, response.content
    body = response.json()
    assert body["status"] == SipTrunk.Status.ACTIVE
    assert body["twilio_trunk_sid"] == "TK1"
    assert body["provider"] == "twilio"
    trunk = await SipTrunk.objects.aget(pk=body["id"])
    assert trunk.livekit_outbound_trunk_id == "ST_out"
    assert body["dids"] == [DID]
    assert FakeTwilio.calls == ["create_trunk", "origination", "number:PN1"]
    assert control.outbound[0]["address"] == "kora.pstn.twilio.com"
    # Twilio cannot send digest credentials inbound, so its ranges are the gate.
    assert (
        control.inbound[0]["allowed_addresses"] == settings.TWILIO_SIP_SIGNALLING_CIDRS
    )
    assert "54.172.60.0/30" in settings.TWILIO_SIP_SIGNALLING_CIDRS
    did = await InboundDid.objects.select_related("channel_connection").aget(e164=DID)
    assert did.channel_connection.provider == "twilio"
    assert did.channel_connection.provider_account_id == "ST_out"


@pytest.mark.parametrize(
    "security",
    [
        {"allowed_addresses": []},
        {"allowed_addresses": [], "auth_username": "carrier"},
        {"allowed_addresses": [], "auth_password": "secret"},
        {"allowed_addresses": ["not-an-address"]},
        {"allowed_addresses": ["0.0.0.0/0"]},
    ],
)
async def test_unprotected_trunk_is_refused(
    owner, contact_centre, monkeypatch, security
):
    control = _use_control(monkeypatch, FakeControl())

    response = await owner(
        "POST",
        "/trunks",
        json={
            "contact_centre_id": str(contact_centre.id),
            "name": "Open",
            "numbers": [DID],
            **security,
        },
    )

    assert response.status_code == 400, response.content
    assert control.inbound == []
    assert not await SipTrunk.objects.filter(name="Open").aexists()


async def test_digest_credentials_alone_protect_a_trunk(
    owner, contact_centre, monkeypatch
):
    control = _use_control(monkeypatch, FakeControl())

    response = await owner(
        "POST",
        "/trunks",
        json={
            "contact_centre_id": str(contact_centre.id),
            "name": "Digest",
            "numbers": [DID],
            "allowed_addresses": [],
            "auth_username": "carrier",
            "auth_password": "secret",
        },
    )

    assert response.status_code == 201, response.content
    assert control.inbound[0]["auth_username"] == "carrier"


async def test_generic_trunk_can_dial_out(owner, contact_centre, monkeypatch):
    control = _use_control(monkeypatch, FakeControl())

    body = {
        "contact_centre_id": str(contact_centre.id),
        "name": "Carrier",
        "numbers": [DID],
        "allowed_addresses": ["10.0.0.1"],
        "outbound_address": "sip:sip.carrier.example:5060;transport=udp",
        "outbound_transport": "udp",
        "outbound_auth_username": "kora",
        "outbound_auth_password": "s3cret",
    }

    response = await owner("POST", "/trunks", json=body)
    assert response.status_code == 201, response.content
    trunk = await SipTrunk.objects.aget(pk=response.json()["id"])
    assert trunk.livekit_outbound_trunk_id == "ST_out"
    sent = control.outbound[0]
    assert sent["address"] == "sip.carrier.example:5060"
    assert sent["numbers"] == [DID] and sent["transport"] == "udp"
    assert sent["auth_username"] == "kora"


async def test_rejected_outbound_leg_disables_the_trunk(
    owner, contact_centre, monkeypatch
):
    control = _use_control(monkeypatch, FakeControl(fail="create_outbound_trunk"))

    response = await owner(
        "POST",
        "/trunks",
        json={
            "contact_centre_id": str(contact_centre.id),
            "name": "Carrier",
            "numbers": [DID],
            "allowed_addresses": ["10.0.0.1"],
            "outbound_address": "sip.carrier.example",
        },
    )

    assert response.status_code == 400
    assert control.inbound == []  # nothing half-provisioned in LiveKit
    trunk = await SipTrunk.objects.aget(name="Carrier")
    assert trunk.status == SipTrunk.Status.DISABLED


async def _live_trunk(organisation, contact_centre) -> SipTrunk:
    trunk = await SipTrunk.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name="Live",
        allowed_addresses=["10.0.0.1"],
        livekit_trunk_id="ST_in",
        livekit_outbound_trunk_id="ST_out",
        livekit_dispatch_rule_id="SDR_1",
    )

    connection = await ChannelConnection.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        channel=ChannelConnection.Channel.VOICE,
        provider="livekit",
        provider_account_id="ST_out",
        inbound_number=DID,
        credential_reference="",
    )

    await InboundDid.objects.acreate(
        organisation=organisation,
        trunk=trunk,
        e164=DID,
        channel_connection=connection,
    )

    return trunk


async def test_disabling_a_trunk_removes_it_from_livekit(
    owner, organisation, contact_centre, monkeypatch
):
    control = _use_control(monkeypatch, FakeControl())
    trunk = await _live_trunk(organisation, contact_centre)

    response = await owner("POST", f"/trunks/{trunk.id}/disable")

    assert response.status_code == 200, response.content
    # LiveKit stops matching calls for these numbers only once both are gone.
    assert control.removed == [{"rule_id": "SDR_1", "trunk_ids": ["ST_in", "ST_out"]}]
    await trunk.arefresh_from_db()
    assert trunk.status == SipTrunk.Status.DISABLED
    assert (trunk.livekit_trunk_id, trunk.livekit_dispatch_rule_id) == ("", "")
    did = await InboundDid.objects.select_related("channel_connection").aget(e164=DID)
    assert did.status == InboundDid.Status.DISABLED
    assert did.channel_connection.status == ChannelConnection.Status.DISABLED


async def test_trunk_stays_active_when_livekit_refuses_removal(
    owner, organisation, contact_centre, monkeypatch
):
    _use_control(monkeypatch, FakeControl(fail="remove_sip"))
    trunk = await _live_trunk(organisation, contact_centre)

    response = await owner("POST", f"/trunks/{trunk.id}/disable")

    assert response.status_code == 400
    await trunk.arefresh_from_db()
    assert trunk.status == SipTrunk.Status.ACTIVE
    assert trunk.livekit_trunk_id == "ST_in"


# A failed Twilio connect leaves nothing behind at either provider.


async def _connect(owner, contact_centre):
    return await owner(
        "POST",
        "/twilio/connect",
        json={
            "contact_centre_id": str(contact_centre.id),
            "account_sid": "AC123",
            "auth_token": "tok",
        },
    )


def _twilio_setup(monkeypatch, settings, twilio=FakeTwilio, *, fail: str = ""):
    settings.LIVEKIT_SIP_URI = "sip:kora.sip.livekit.cloud"
    twilio.calls = []
    monkeypatch.setattr(
        "apps.telephony.services.setup.provision.TwilioTrunkingClient", twilio
    )

    return _use_control(monkeypatch, FakeControl(fail=fail))


async def test_failed_twilio_connect_removes_what_it_created(
    owner, contact_centre, monkeypatch, settings
):
    control = _twilio_setup(monkeypatch, settings, fail="create_outbound_trunk")

    response = await _connect(owner, contact_centre)

    assert response.status_code == 400, response.content
    # The media server's own text stays out of what the user sees.
    assert "bad address" not in response.json()["detail"]
    assert "Twilio could not be connected" in response.json()["detail"]
    assert FakeTwilio.calls[-2:] == ["delete_trunk:TK1", "delete_list:CL1"]
    assert control.removed == [{"rule_id": "SDR_1", "trunk_ids": ["ST_1"]}]
    trunk = await SipTrunk.objects.aget()
    assert trunk.status == SipTrunk.Status.ERROR
    assert "TK1" not in trunk.last_error


async def test_failed_twilio_step_removes_only_what_exists(
    owner, contact_centre, monkeypatch, settings
):
    class NumberRefused(FakeTwilio):
        async def associate_phone_number(self, **kwargs) -> dict:
            raise ValidationError("number is in use")

    control = _twilio_setup(monkeypatch, settings, NumberRefused)

    response = await _connect(owner, contact_centre)

    assert response.status_code == 400, response.content
    assert "number is in use" in response.json()["detail"]
    assert NumberRefused.calls[-2:] == ["delete_trunk:TK1", "delete_list:CL1"]
    assert control.removed == []


async def test_failed_cleanup_keeps_the_original_error_and_the_leftover_ids(
    owner, contact_centre, monkeypatch, settings
):
    class DeleteRefused(FakeTwilio):
        async def delete_trunk(self, *, trunk_sid: str) -> None:
            raise ValidationError("delete refused")

    _twilio_setup(monkeypatch, settings, DeleteRefused, fail="create_outbound_trunk")

    response = await _connect(owner, contact_centre)

    assert "Twilio could not be connected" in response.json()["detail"]
    assert DeleteRefused.calls[-1] == "delete_list:CL1"
    trunk = await SipTrunk.objects.aget()
    assert "TK1" in trunk.last_error


@pytest.mark.parametrize("status_code", [204, 404])
@respx.mock
async def test_twilio_delete_accepts_an_empty_or_missing_resource(status_code):
    route = respx.delete("https://trunking.twilio.com/v1/Trunks/TK1").mock(
        return_value=httpx.Response(status_code)
    )

    await TwilioTrunkingClient(account_sid="AC1", auth_token="t").delete_trunk(
        trunk_sid="TK1"
    )

    assert route.called
