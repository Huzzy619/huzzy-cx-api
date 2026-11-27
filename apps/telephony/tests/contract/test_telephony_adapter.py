"""Contract tests for the telephony adapter.

Every provider adapter must satisfy the same contract. Webhooks are signed the
way a LiveKit server signs them.
"""

import json

import pytest

from apps.telephony.providers.livekit import LiveKitTelephonyAdapter
from apps.telephony.registry import get_telephony_adapter, is_supported_provider
from testkit.livekit import signed_headers

pytestmark = pytest.mark.contract

KEY = "devkey"
SECRET = "contract-secret-of-at-least-32-chars"


@pytest.fixture
def adapter():
    return LiveKitTelephonyAdapter(api_key=KEY, api_secret=SECRET)


def _body(event="participant_joined", **participant):
    return json.dumps(
        {
            "id": "evt-1",
            "event": event,
            "createdAt": 1_700_000_000,
            "room": {"name": "call-1", "sid": "RM_1"},
            "participant": {
                "kind": "SIP",
                "attributes": {
                    "sip.callID": "call-id-1",
                    "sip.trunkID": "ST_1",
                    "sip.phoneNumber": "+2348011111111",
                    "sip.trunkPhoneNumber": "+2348000000000",
                },
                **participant,
            },
        }
    ).encode()


def _signed(body, secret=SECRET):
    return signed_headers(body, api_key=KEY, api_secret=secret)


def test_valid_signature_is_accepted(adapter):
    body = _body()
    assert adapter.verify_webhook(headers=_signed(body), body=body) is True


def test_invalid_signature_is_rejected(adapter):
    body = _body()
    wrong = _signed(body, secret="another-secret-of-at-least-32-chars")
    assert adapter.verify_webhook(headers=wrong, body=body) is False
    assert adapter.verify_webhook(headers={}, body=body) is False
    assert adapter.verify_webhook(headers=_signed(body), body=body + b" ") is False


def test_parse_webhook_normalises_events(adapter):
    body = _body()

    (event,) = adapter.parse_webhook(headers=_signed(body), body=body)

    assert event.provider_connection_id == "ST_1"
    assert event.provider_call_id == "call-id-1"
    assert event.provider_event_id == "evt-1"
    assert event.event_type == "call.initiated"
    assert event.to_number == "+2348000000000"


def test_unrelated_events_are_ignored(adapter):
    body = _body(event="track_published")
    assert adapter.parse_webhook(headers=_signed(body), body=body) == []


def test_capabilities_declared_explicitly(adapter):
    capabilities = adapter.capabilities()
    assert capabilities.inbound_voice is True
    assert capabilities.outbound_calls is True


@pytest.mark.parametrize("slug", ["mock", "", "acme"])
def test_there_is_no_stand_in_provider(slug, settings):
    assert is_supported_provider("mock") is False
    if slug:
        with pytest.raises(RuntimeError, match="Unsupported"):
            get_telephony_adapter(slug)
    else:
        settings.TELEPHONY_PROVIDER = "livekit"
        assert isinstance(get_telephony_adapter(slug), LiveKitTelephonyAdapter)
