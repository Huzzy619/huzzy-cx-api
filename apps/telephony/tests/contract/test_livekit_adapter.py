"""Contract tests for the LiveKit SIP/room telephony adapter.

The adapter must satisfy the same contract as the mock adapter: verify signed
webhooks, normalise provider payloads into canonical events and declare its
capabilities. A real carrier sandbox must pass the identical tests.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest
from django.test import override_settings

from apps.telephony.providers.livekit import LiveKitTelephonyAdapter
from apps.telephony.registry import get_telephony_adapter, is_supported_provider

pytestmark = pytest.mark.contract

API_KEY = "lk-key"
API_SECRET = "lk-secret"


@pytest.fixture
def adapter():
    return LiveKitTelephonyAdapter(api_key=API_KEY, api_secret=API_SECRET)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _webhook_token(body: bytes, *, secret: str = API_SECRET) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url(
        json.dumps(
            {
                "iss": API_KEY,
                "exp": int(time.time()) + 300,
                "sha256": base64.b64encode(
                    hashlib.sha256(body).digest()
                ).decode(),
            }
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode()
    signature = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url(signature)}"


def _signed_headers(body: bytes, *, secret: str = API_SECRET) -> dict[str, str]:
    return {"authorization": f"Bearer {_webhook_token(body, secret=secret)}"}


def _body(payload: dict) -> bytes:
    return json.dumps(payload).encode()


def test_valid_signature_is_accepted(adapter):
    body = _body({"event": "room_started", "room": {}})
    assert adapter.verify_webhook(headers=_signed_headers(body), body=body) is True


def test_wrong_secret_is_rejected(adapter):
    body = _body({"event": "room_started", "room": {}})
    headers = _signed_headers(body, secret="not-the-secret")
    assert adapter.verify_webhook(headers=headers, body=body) is False


def test_tampered_body_is_rejected(adapter):
    body = _body({"event": "room_started", "room": {}})
    headers = _signed_headers(body)
    tampered = _body({"event": "room_started", "room": {"tampered": True}})
    assert adapter.verify_webhook(headers=headers, body=tampered) is False


def test_missing_header_is_rejected(adapter):
    body = _body({"event": "room_started", "room": {}})
    assert adapter.verify_webhook(headers={}, body=body) is False


def test_expired_token_is_rejected(adapter):
    body = _body({"event": "room_started", "room": {}})
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url(
        json.dumps(
            {
                "exp": int(time.time()) - 1000,
                "sha256": base64.b64encode(hashlib.sha256(body).digest()).decode(),
            }
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode()
    signature = hmac.new(API_SECRET.encode(), signing_input, hashlib.sha256).digest()
    token = f"{header}.{payload}.{_b64url(signature)}"
    assert (
        adapter.verify_webhook(
            headers={"authorization": f"Bearer {token}"}, body=body
        )
        is False
    )


def test_parse_webhook_normalises_sip_join(adapter):
    body = _body(
        {
            "id": "evt-lk-1",
            "event": "participant_joined",
            "createdAt": "2026-10-12T10:30:00Z",
            "room": {
                "name": "room-1",
                "sid": "RM_1",
                "metadata": json.dumps({"provider_connection_id": "acct-1"}),
            },
            "participant": {
                "sid": "PA_1",
                "kind": "SIP",
                "attributes": {
                    "sip.callID": "call-1",
                    "sip.trunkID": "ST_1",
                    "sip.phoneNumber": "+2348011111111",
                    "sip.trunkPhoneNumber": "+2348000000000",
                },
            },
        }
    )

    events = adapter.parse_webhook(headers=_signed_headers(body), body=body)

    assert len(events) == 1
    event = events[0]
    assert event.provider_connection_id == "ST_1"
    assert event.provider_call_id == "call-1"
    assert event.provider_event_id == "evt-lk-1"
    assert event.event_type == "call.initiated"
    assert event.room_name == "room-1"
    assert event.to_number == "+2348000000000"
    assert event.from_number == "+2348011111111"


def test_parse_webhook_ignores_missing_kind(adapter):
    body = _body(
        {
            "event": "participant_joined",
            "room": {"name": "call-1"},
            "participant": {
                "sid": "PA_1",
                "attributes": {
                    "sip.callID": "call-1",
                    "sip.trunkPhoneNumber": "+2348000000000",
                },
            },
        }
    )
    assert adapter.parse_webhook(headers=_signed_headers(body), body=body) == []


def test_parse_webhook_ignores_agent_participant(adapter):
    body = _body(
        {
            "event": "participant_joined",
            "room": {"metadata": json.dumps({"provider_connection_id": "acct-1"})},
            "participant": {"kind": "AGENT", "sid": "PA_agent"},
        }
    )
    assert adapter.parse_webhook(headers=_signed_headers(body), body=body) == []


def test_parse_webhook_ignores_unknown_event(adapter):
    body = _body({"event": "track_published", "room": {}})
    assert adapter.parse_webhook(headers=_signed_headers(body), body=body) == []


def test_room_finished_maps_to_call_ended(adapter):
    body = _body(
        {
            "id": "evt-lk-2",
            "event": "room_finished",
            "room": {
                "sid": "RM_1",
                "metadata": json.dumps({"provider_connection_id": "acct-1"}),
            },
        }
    )
    events = adapter.parse_webhook(headers=_signed_headers(body), body=body)
    assert [e.event_type for e in events] == ["call.ended"]


def test_capabilities_declared_explicitly(adapter):
    capabilities = adapter.capabilities()
    assert capabilities.inbound_voice is True
    assert capabilities.bidirectional_audio_stream is True
    assert capabilities.transfer is True
    assert capabilities.recording_access is True


@override_settings(LIVEKIT_API_KEY=API_KEY, LIVEKIT_API_SECRET=API_SECRET)
def test_registry_selects_livekit_adapter():
    assert is_supported_provider("livekit") is True
    assert isinstance(get_telephony_adapter("livekit"), LiveKitTelephonyAdapter)


def test_registry_rejects_unknown_provider():
    assert is_supported_provider("nope") is False
    with pytest.raises(RuntimeError):
        get_telephony_adapter("nope")
