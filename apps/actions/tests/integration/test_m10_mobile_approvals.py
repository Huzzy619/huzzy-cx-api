"""M10: approvals on the phone (research/mobile/sprints/M10).

A phone approves only with a step-up token: short-lived, single use, bound to
the phone and the decision. Approvers are told live and by push; once someone
decides, the other phones' banners are replaced.
"""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from asgiref.sync import sync_to_async
from django.test import override_settings
from django.utils import timezone

from apps.actions.live import approvals_group, notify_decided, notify_pending
from apps.actions.models import ActionRequest, ApprovalDecision
from apps.actions.services.policy import ensure_refund_definition
from apps.actions.services.submit import submit_action
from apps.common.idempotency import covered
from apps.identity.models import OrganisationMembership
from apps.notifications.models import NotificationInboxItem
from apps.notifications.services.delivery.push import build_message
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "m10-approvals-secret-32-bytes-ok"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    PUSH_PROVIDER="console",
    TEMPORAL_HRA="celery",
    HRA_LEDGER_BASE_URL="",
)
PASSWORD = "secret-pass"
PHONE = "3c1d2e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f"
MOBILE = {
    "X-Kora-Client": "mobile/1.2.0 (ios)",
    "X-Kora-Device-Id": PHONE,
    "X-Kora-Device-Name": "iPhone 16",
}


@pytest.fixture(autouse=True)
def _env():
    with override_settings(**SETTINGS):
        yield


async def _member(organisation, role):
    user = await factories.UserFactory.create(password=PASSWORD)
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    return user


async def _signed_in(user, *, mobile: bool) -> AuthenticatedTestAsyncClient:
    response = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers=MOBILE if mobile else {},
    )

    assert response.status_code == 200, response.content
    return AuthenticatedTestAsyncClient(token=response.json()["access_token"])


async def _request(organisation, interaction, amount="5000") -> ActionRequest:
    """A refund an agent asked for; under 10,000 needs one supervisor."""

    agent = await _member(organisation, OrganisationMembership.Role.AGENT)
    interaction.customer_verified = True
    await interaction.asave(update_fields=["customer_verified"])
    await sync_to_async(ensure_refund_definition)(organisation)

    return await submit_action(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        code="refund",
        amount=Decimal(amount),
        payload={"reason": "Charged twice for the same order."},
        user_id=agent.id,
        initiated_by="user",
        is_service=False,
    )


async def _step_up(client, method="biometric", scope="approval.decide"):
    response = await client.post(
        "/api/v1/auth/step-up",
        json={"method": method, "scope": scope},
        headers=MOBILE,
    )

    assert response.status_code == 200, response.content
    return response.json()["step_up_token"]


def _decide(client, organisation, request, verb, *, token=None, body=None):
    headers = {**MOBILE, **({"X-Kora-Step-Up": token} if token else {})}
    return client.post(
        f"/api/v1/{organisation.id}/actions/{request.id}/{verb}",
        json=body or {},
        headers=headers,
    )


# --- Step-up ------------------------------------------------------------------------


async def test_a_phone_cannot_approve_without_a_step_up(db, organisation, interaction):
    request = await _request(organisation, interaction)
    supervisor = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    phone = await _signed_in(supervisor, mobile=True)

    refused = await _decide(phone, organisation, request, "approve")

    assert refused.status_code == 403
    assert refused.json()["code"] == "step_up_required"
    await request.arefresh_from_db()
    assert request.status == ActionRequest.Status.PENDING_APPROVAL


async def test_approving_with_face_id_is_audited(db, organisation, interaction):
    request = await _request(organisation, interaction)
    supervisor = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    phone = await _signed_in(supervisor, mobile=True)
    token = await _step_up(phone)

    response = await _decide(phone, organisation, request, "approve", token=token)

    assert response.status_code == 200, response.content
    decision = await ApprovalDecision.objects.aget(request=request)
    assert decision.channel == ApprovalDecision.Channel.APP
    assert decision.step_up_method == "biometric"
    assert decision.device_session_id is not None


async def test_a_step_up_token_works_once(db, organisation, interaction):
    first = await _request(organisation, interaction)
    second = await _request(organisation, interaction)
    supervisor = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    phone = await _signed_in(supervisor, mobile=True)
    token = await _step_up(phone)

    assert (
        await _decide(phone, organisation, first, "approve", token=token)
    ).status_code == 200
    reused = await _decide(phone, organisation, second, "approve", token=token)

    assert reused.status_code == 403


async def test_reject_from_the_notification_cannot_approve(
    db, organisation, interaction
):
    request = await _request(organisation, interaction)
    supervisor = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    phone = await _signed_in(supervisor, mobile=True)

    unlock = await _step_up(phone, method="device_unlock", scope="approval.reject")
    refused = await _decide(phone, organisation, request, "approve", token=unlock)
    assert refused.status_code == 403

    unlock = await _step_up(phone, method="device_unlock", scope="approval.reject")
    rejected = await _decide(
        phone,
        organisation,
        request,
        "reject",
        token=unlock,
        body={"from_notification": True, "reason": "Rejected from the notification"},
    )

    assert rejected.status_code == 200, rejected.content
    decision = await ApprovalDecision.objects.aget(request=request)
    assert decision.channel == ApprovalDecision.Channel.NOTIFICATION
    assert decision.step_up_method == "device_unlock"
    assert decision.reason == "Rejected from the notification"


async def test_step_up_rules(db, organisation):
    supervisor = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    phone = await _signed_in(supervisor, mobile=True)
    web = await _signed_in(supervisor, mobile=False)

    # An unlock alone is never enough to approve.
    weak = await phone.post(
        "/api/v1/auth/step-up",
        json={"method": "device_unlock", "scope": "approval.decide"},
        headers=MOBILE,
    )

    assert weak.status_code in (400, 422)
    # The web console has no phone to step up on.
    no_phone = await web.post("/api/v1/auth/step-up", json={"method": "biometric"})
    assert no_phone.status_code in (400, 422)


async def test_the_web_console_decides_as_before(db, organisation, interaction):
    request = await _request(organisation, interaction)
    supervisor = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    web = await _signed_in(supervisor, mobile=False)

    response = await web.post(f"/api/v1/{organisation.id}/actions/{request.id}/reject")

    assert response.status_code == 200, response.content
    decision = await ApprovalDecision.objects.aget(request=request)
    assert decision.channel == ApprovalDecision.Channel.WEB
    assert decision.step_up_method == ""


async def test_a_double_tap_is_one_decision(db, organisation, interaction):
    """Retries with the same Idempotency-Key are replayed by the middleware
    (apps/common/tests/test_idempotency.py); a second decision is refused."""

    request = await _request(organisation, interaction)
    supervisor = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    phone = await _signed_in(supervisor, mobile=True)
    base = f"/api/v1/{organisation.id}/actions/{request.id}"
    assert covered(f"{base}/approve") and covered(f"{base}/reject")

    first = await _decide(
        phone, organisation, request, "reject", token=await _step_up(phone)
    )
    second = await _decide(
        phone, organisation, request, "reject", token=await _step_up(phone)
    )

    assert first.status_code == 200
    assert second.status_code in (400, 409, 422)
    assert await ApprovalDecision.objects.filter(request=request).acount() == 1


# --- Typed detail -------------------------------------------------------------------


async def test_detail_says_who_asked_why_and_who_can_decide(
    db, organisation, interaction
):
    request = await _request(organisation, interaction)
    supervisor = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    phone = await _signed_in(supervisor, mobile=True)

    response = await phone.get(
        f"/api/v1/{organisation.id}/actions/{request.id}", headers=MOBILE
    )
    pending = await phone.get(
        f"/api/v1/{organisation.id}/actions?status=pending", headers=MOBILE
    )

    detail = response.json()
    assert detail["request_reason"] == "Charged twice for the same order."
    assert detail["customer_verified"] is True
    assert detail["required_roles"] == ["supervisor"]
    assert detail["awaiting_me"] is True
    assert detail["expires_at"]
    assert [row["id"] for row in pending.json()["items"]] == [str(request.id)]


# --- Telling approvers --------------------------------------------------------------


async def test_only_eligible_approvers_are_notified(db, organisation, interaction):
    request = await _request(organisation, interaction)
    supervisor = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    finance = await _member(organisation, OrganisationMembership.Role.FINANCE_APPROVER)

    with (
        patch("apps.actions.live.apublish", new=AsyncMock()) as publish,
        patch(
            "apps.notifications.services.delivery.dispatch.deliver_notification",
            new=AsyncMock(),
        ) as deliver,
    ):
        sent = await notify_pending(
            request_id=request.id, organisation_id=organisation.id
        )

    assert sent == 1
    items = [item async for item in NotificationInboxItem.objects.all()]
    assert [item.user_id for item in items] == [supervisor.id]
    assert finance.id not in [item.user_id for item in items]
    assert deliver.await_count == 1
    group, frame, payload = publish.call_args.args
    assert group == approvals_group(organisation.id, "supervisor")
    assert frame == "approval.created"
    assert payload["id"] == str(request.id)


async def test_approval_pushes_have_review_and_reject(db, organisation, interaction):
    request = await _request(organisation, interaction)
    supervisor = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    item = await NotificationInboxItem.objects.acreate(
        organisation_id=organisation.id,
        user_id=supervisor.id,
        title="Approve refund of ₦5,000?",
        body="",
        payload={
            "event_type": "high_risk_action.pending_approval",
            "request_id": str(request.id),
        },
        expires_at=timezone.now() + timedelta(hours=1),
    )

    message = build_message(
        item,
        event_type="high_risk_action.pending_approval",
        severity=None,
        details=False,
        badge=1,
    )

    assert message.category == "APPROVAL"
    assert message.collapse_key == f"approval:{request.id}"
    assert message.push_class == "time_sensitive"
    # No amount on the lock screen without the details opt-in.
    assert "₦" not in message.title


async def test_once_decided_other_phones_are_told(db, organisation, interaction):
    request = await _request(organisation, interaction)
    deciding = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)
    other = await _member(organisation, OrganisationMembership.Role.SUPERVISOR)

    with (
        patch(
            "apps.notifications.services.delivery.dispatch.deliver_notification",
            new=AsyncMock(),
        ),
        patch("apps.actions.live.apublish", new=AsyncMock()),
    ):
        await notify_pending(request_id=request.id, organisation_id=organisation.id)

    web = await _signed_in(deciding, mobile=False)

    with (
        patch("apps.actions.live.apublish", new=AsyncMock()) as publish,
        patch(
            "apps.notifications.services.delivery.push.push_approval_closed",
            new=AsyncMock(),
        ) as replaced,
    ):
        response = await web.post(
            f"/api/v1/{organisation.id}/actions/{request.id}/reject"
        )
        assert response.status_code == 200, response.content

    frame, payload = publish.call_args.args[1:]
    assert frame == "approval.decided"
    assert payload["status"] == "rejected"
    assert replaced.await_args.kwargs["user_id"] == other.id
    assert replaced.await_args.kwargs["title"].startswith("Rejected by")
    assert not await NotificationInboxItem.objects.filter(
        read_at__isnull=True
    ).aexists()

    # Running it again (the outbox's rejected event) sends nothing new.
    with (
        patch(
            "apps.notifications.services.delivery.push.push_approval_closed",
            new=AsyncMock(),
        ) as again,
        patch("apps.actions.live.apublish", new=AsyncMock()),
    ):
        await notify_decided(request_id=request.id, organisation_id=organisation.id)

    again.assert_not_awaited()
