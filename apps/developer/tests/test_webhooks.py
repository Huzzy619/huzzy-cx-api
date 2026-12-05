"""Svix dispatch, App Portal session, operational webhook and isolation."""

import base64
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from django.test import override_settings

from apps.common.outbox import write_outbox_event
from apps.developer.catalog import PUBLIC_EVENT_NAMES, public_event_type
from apps.developer.models import WebhookHealth, WebhookSendAudit
from apps.developer.services.dispatch import dispatch_envelope
from workers.outbox_tasks import handle_domain_event, svix_dispatch_message

pytestmark = pytest.mark.integration

WHSEC = "whsec_" + base64.b64encode(b"operational-secret-0123456789ab").decode()


def _envelope(organisation, event_type="interaction.completed"):
    event = write_outbox_event(
        organisation=organisation,
        aggregate_type="interaction",
        aggregate_id=uuid4(),
        event_type=event_type,
        payload={"channel": "voice", "status": "completed"},
    )
    return event.envelope()


def test_duplicate_drain_creates_one_message_with_same_idempotency_key(
    db, organisation, fake_svix
):
    envelope = _envelope(organisation)

    first = svix_dispatch_message(envelope)
    second = svix_dispatch_message(envelope)

    assert first == second
    assert fake_svix.create_calls == 1
    message = fake_svix.messages[0]
    assert message.idempotency_key == envelope["event_id"]
    assert message.event_id == envelope["event_id"]
    assert message.event_type == "interaction.completed"
    assert message.app_uid == f"org_{organisation.id}"
    assert message.payload["data"]["resource_id"] == envelope["aggregate_id"]
    audit = WebhookSendAudit.objects.get(outbox_id=envelope["event_id"])
    assert audit.status == WebhookSendAudit.Status.SENT
    organisation.refresh_from_db()
    assert organisation.svix_app_uid == f"org_{organisation.id}"


def test_failed_send_is_audited_and_retried(db, organisation, fake_svix):
    envelope = _envelope(organisation)
    fake_svix.fail_next_creates = 1
    with pytest.raises(RuntimeError):
        dispatch_envelope(envelope, provider=fake_svix)
    audit = WebhookSendAudit.objects.get(outbox_id=envelope["event_id"])
    assert audit.status == WebhookSendAudit.Status.FAILED

    dispatch_envelope(envelope, provider=fake_svix)
    audit.refresh_from_db()
    assert audit.status == WebhookSendAudit.Status.SENT
    assert len(fake_svix.messages) == 1


def test_non_public_events_are_not_dispatched(db, organisation, fake_svix):
    envelope = _envelope(organisation, "interaction.ringing")
    assert dispatch_envelope(envelope, provider=fake_svix) is None
    assert fake_svix.create_calls == 0


def test_handoff_maps_to_escalated_and_catalog_is_closed():
    assert public_event_type("interaction.handoff_requested") == "interaction.escalated"
    assert public_event_type("interaction.assignment_offered") is None
    assert {"interaction.completed", "interaction.escalated"} <= PUBLIC_EVENT_NAMES
    assert all(
        n.split(".")[0] in {"interaction", "campaign", "callback", "high_risk_action"}
        for n in PUBLIC_EVENT_NAMES
    )


def test_handle_domain_event_fans_out_to_svix(db, organisation, fake_svix):
    envelope = _envelope(organisation, "callback.requested")
    handle_domain_event(envelope)
    assert [m.event_type for m in fake_svix.messages] == ["callback.requested"]


def test_dispatch_is_noop_when_svix_not_configured(db, organisation):
    envelope = _envelope(organisation)
    with override_settings(SVIX_AUTH_TOKEN=""):
        assert svix_dispatch_message(envelope) is None
    assert WebhookSendAudit.objects.count() == 0


def test_sync_public_event_types_upserts_catalog(fake_svix):
    from apps.developer.catalog import PUBLIC_EVENT_NAMES
    from apps.developer.services.event_types import sync_public_event_types

    synced = sync_public_event_types(provider=fake_svix)
    assert set(synced) == set(PUBLIC_EVENT_NAMES)
    assert set(fake_svix.event_types) == set(PUBLIC_EVENT_NAMES)


async def test_portal_session_returns_url_only(client, owner, fake_svix):
    with override_settings(SVIX_AUTH_TOKEN="testsk_super_secret_token"):
        response = await client.post(
            f"{owner.base}/svix/portal-session", headers=owner.headers
        )
    assert response.status_code == 200, response.content
    body = response.json()
    assert set(body) == {"url", "expires_in_seconds"}
    assert body["url"].startswith("https://")
    assert "testsk_super_secret_token" not in response.content.decode()
    assert fake_svix.portal_calls == [f"org_{owner.organisation.id}"]


async def test_portal_session_without_svix_is_clear_error(client, owner):
    with override_settings(SVIX_AUTH_TOKEN=""):
        response = await client.post(
            f"{owner.base}/svix/portal-session", headers=owner.headers
        )
    assert response.status_code == 503
    assert response.json()["code"] == "svix_not_configured"


async def test_webhook_events_catalog(client, owner):
    response = await client.get(f"{owner.base}/webhook-events", headers=owner.headers)
    assert response.status_code == 200
    names = {e["name"] for e in response.json()["events"]}
    assert names == set(PUBLIC_EVENT_NAMES)


def _signed(payload: dict, *, secret=WHSEC, msg_id="msg_op_1"):
    from svix.webhooks import Webhook

    body = json.dumps(payload)
    ts = datetime.fromtimestamp(int(time.time()), tz=UTC)
    signature = Webhook(secret).sign(msg_id, ts, body)
    headers = {
        "svix-id": msg_id,
        "svix-timestamp": str(int(ts.timestamp())),
        "svix-signature": signature,
    }
    return body, headers


async def _post_operational(client, body, headers):
    return await client.post(
        "/api/v1/internal/svix/operational",
        data=body,
        headers={"Content-Type": "application/json", **headers},
    )


@override_settings(SVIX_OPERATIONAL_WEBHOOK_SECRET=WHSEC)
async def test_endpoint_disabled_flags_org_health(client, owner):
    payload = {
        "type": "endpoint.disabled",
        "data": {
            "appId": "app_1",
            "appUid": f"org_{owner.organisation.id}",
            "endpointId": "ep_1",
        },
    }
    body, headers = _signed(payload)
    response = await _post_operational(client, body, headers)
    assert response.status_code == 200, response.content

    health = await WebhookHealth.objects.aget(organisation=owner.organisation)
    assert health.status == WebhookHealth.Status.DISABLED
    assert health.endpoint_id == "ep_1"
    assert health.last_disabled_at is not None

    read = await client.get(f"{owner.base}/webhook-health", headers=owner.headers)
    assert read.status_code == 200
    assert read.json()["status"] == "disabled"


@override_settings(SVIX_OPERATIONAL_WEBHOOK_SECRET=WHSEC)
async def test_attempt_failing_degrades_and_recovered_heals(client, owner):
    uid = f"org_{owner.organisation.id}"
    for event_type, expected in (
        ("message.attempt.failing", "degraded"),
        ("message.attempt.recovered", "healthy"),
    ):
        body, headers = _signed(
            {"type": event_type, "data": {"appUid": uid, "endpointId": "ep_2"}}
        )
        assert (await _post_operational(client, body, headers)).status_code == 200
        health = await WebhookHealth.objects.aget(organisation=owner.organisation)
        assert health.status == expected


@override_settings(SVIX_OPERATIONAL_WEBHOOK_SECRET=WHSEC)
async def test_tampered_operational_payload_fails_verification(client, owner):
    payload = {
        "type": "endpoint.disabled",
        "data": {"appUid": f"org_{owner.organisation.id}", "endpointId": "ep_1"},
    }
    body, headers = _signed(payload)
    tampered = body.replace("ep_1", "ep_evil")
    response = await _post_operational(client, tampered, headers)
    assert response.status_code == 401
    assert not await WebhookHealth.objects.aexists()

    unsigned = await _post_operational(client, body, {})
    assert unsigned.status_code == 401

    wrong_secret = (
        "whsec_" + base64.b64encode(b"another-secret-0123456789abcdef").decode()
    )
    forged_body, forged_headers = _signed(payload, secret=wrong_secret)
    forged = await _post_operational(client, forged_body, forged_headers)
    assert forged.status_code == 401


async def test_operational_endpoint_requires_secret_configured(client, db):
    with override_settings(SVIX_OPERATIONAL_WEBHOOK_SECRET=""):
        response = await _post_operational(client, "{}", {})
    assert response.status_code == 503


@override_settings(SVIX_OPERATIONAL_WEBHOOK_SECRET=WHSEC)
async def test_unknown_app_is_acknowledged_without_side_effects(client, db):
    body, headers = _signed(
        {"type": "endpoint.disabled", "data": {"appUid": "org_not-a-uuid"}}
    )
    assert (await _post_operational(client, body, headers)).status_code == 200
    assert not await WebhookHealth.objects.aexists()


@override_settings(SVIX_OPERATIONAL_WEBHOOK_SECRET=WHSEC)
async def test_tenant_isolation_for_health_and_portal(
    client, owner, other_owner, fake_svix
):
    body, headers = _signed(
        {
            "type": "endpoint.disabled",
            "data": {
                "appUid": f"org_{other_owner.organisation.id}",
                "endpointId": "ep_b",
            },
        }
    )
    assert (await _post_operational(client, body, headers)).status_code == 200

    mine = (
        await client.get(f"{owner.base}/webhook-health", headers=owner.headers)
    ).json()
    assert mine["status"] == "healthy"
    assert mine["endpoint_id"] == ""

    theirs = await client.get(
        f"{other_owner.base}/webhook-health", headers=owner.headers
    )
    assert theirs.status_code in (401, 404)

    with override_settings(SVIX_AUTH_TOKEN="testsk_x"):
        await client.post(f"{owner.base}/svix/portal-session", headers=owner.headers)
    assert fake_svix.portal_calls == [f"org_{owner.organisation.id}"]
    assert f"org_{other_owner.organisation.id}" not in fake_svix.portal_calls


def test_voice_worker_has_no_svix_import():
    root = Path(__file__).resolve().parents[3] / "voice_worker"
    assert root.exists()
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file()
        and ".venv" not in path.parts
        and path.suffix in {".py", ".toml", ".txt"}
        and "svix" in path.read_text(errors="ignore").lower()
    ]
    assert offenders == []
