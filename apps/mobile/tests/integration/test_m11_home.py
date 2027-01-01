"""M11: owner and admin Home, Reports, billing, team and campaigns on the phone
(research/mobile/sprints/M11)."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from asgiref.sync import sync_to_async
from django.test import override_settings
from django.utils import timezone

from apps.actions.models import ActionRequest
from apps.actions.services.policy import ensure_refund_definition
from apps.campaigns.models import OutboundCampaign
from apps.identity.models import OrganisationMembership
from apps.interactions.models import Interaction, InteractionAssignment
from apps.messaging.models import MessagingChannel
from apps.mobile.home import top_issue, window
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "m11-home-test-secret-32-bytes-ok"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    BILLING_LOW_BALANCE_THRESHOLD=100,
)
Role = OrganisationMembership.Role


@pytest.fixture(autouse=True)
def _env():
    with override_settings(**AUTH):
        yield


async def _client(organisation, role=Role.OWNER) -> AuthenticatedTestAsyncClient:
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return AuthenticatedTestAsyncClient(token=token)


async def _conversations(organisation, contact_centre, channel_connection, *, when):
    """Four AI-resolved, one escalated and one abandoned, all finished."""

    agent = await factories.AgentProfileFactory.create(organisation=organisation)

    async def make(status, escalate=False):
        row = await factories.InteractionFactory.create(
            organisation=organisation,
            contact_centre=contact_centre,
            channel_connection=channel_connection,
            status=status,
            started_at=when,
            answered_at=when,
            ended_at=when + timedelta(seconds=90),
        )
        if escalate:
            await InteractionAssignment.objects.acreate(
                interaction=row, agent=agent, status=InteractionAssignment.Status.ENDED
            )

    for _ in range(4):
        await make(Interaction.Status.COMPLETED)

    await make(Interaction.Status.COMPLETED, escalate=True)
    await make(Interaction.Status.ABANDONED)


def _home(organisation, period="7d"):
    return f"/api/v1/{organisation.id}/mobile/home?period={period}"


async def test_owner_home_matches_web_figures_in_one_small_response(
    organisation, contact_centre, channel_connection
):
    await _conversations(
        organisation,
        contact_centre,
        channel_connection,
        when=timezone.now() - timedelta(days=2),
    )

    owner = await _client(organisation)

    response = await owner.get(_home(organisation))

    assert response.status_code == 200, response.content
    assert len(response.content) <= 5 * 1024
    body = response.json()
    fleet = body["fleet"]
    assert fleet["conversations"] == 6
    assert fleet["ai_resolved_rate"] == round(4 * 100 / 6, 1)
    assert fleet["escalated_rate"] == round(1 * 100 / 6, 1)
    # The sparkline buckets add up to the tile and cover the whole week.
    assert len(fleet["series"]["conversations"]) == 7
    assert sum(fleet["series"]["conversations"]) == 6
    # Web Overview asks /analytics/summary for the same range: same numbers.
    web = await owner.get(
        f"/api/v1/{organisation.id}/analytics/summary",
        query_params={"from": body["start"], "to": body["end"]},
    )
    assert web.json()["current"]["ai_resolved_rate"] == fleet["ai_resolved_rate"]
    assert web.json()["current"]["conversations"] == fleet["conversations"]
    # The owner sees approvals, credits and the floor; workspace health too.
    assert body["approvals_pending"] == 0
    assert body["credits"] == {"balance": 0, "low": True}
    assert body["floor"]["waiting"] == 0
    assert body["workspace"] is not None
    assert body["top_issue"]["kind"] == "credits_low"


async def test_each_persona_sees_only_its_blocks(organisation):
    admin = await (await _client(organisation, Role.ADMIN)).get(_home(organisation))
    assert admin.status_code == 200, admin.content
    body = admin.json()
    assert body["workspace"]["seats_active"] >= 1
    # An admin doesn't decide approvals or watch the floor.
    assert body["approvals_pending"] is None
    assert body["floor"] is None

    supervisor = await (await _client(organisation, Role.SUPERVISOR)).get(
        _home(organisation)
    )
    assert supervisor.status_code == 200
    assert supervisor.json()["workspace"] is None
    assert supervisor.json()["credits"] is None

    for role in (Role.AGENT, Role.FINANCE_APPROVER):
        refused = await (await _client(organisation, role)).get(_home(organisation))
        assert refused.status_code == 403, role


async def test_admin_home_lists_integrations_and_recent_changes(organisation):
    from apps.audit.models import AuditEvent
    from apps.integrations.models import IntegrationSource

    await IntegrationSource.objects.acreate(
        organisation=organisation,
        name="Orders API",
        source_type=IntegrationSource.SourceType.OPENAPI,
        status=IntegrationSource.Status.ERROR,
    )

    admin = await _client(organisation, Role.ADMIN)
    actor = await factories.UserFactory.create(full_name="Ada Obi")
    await AuditEvent.objects.acreate(
        organisation=organisation,
        actor_type=AuditEvent.ActorType.USER,
        actor_id=str(actor.id),
        action="voice_agent.published",
        resource_type="voice_agent",
        occurred_at=timezone.now(),
    )

    workspace = (await admin.get(_home(organisation))).json()["workspace"]

    assert workspace["integrations"][0]["name"] == "Orders API"
    assert workspace["integrations"][0]["health"] == "down"
    assert workspace["integrations"][0]["can_retry"] is True

    assert workspace["recent_changes"][0] == {
        "at": workspace["recent_changes"][0]["at"],
        "actor": "Ada Obi",
        "summary": "Voice agent published",
    }


async def test_a_channel_down_is_the_top_issue(organisation, contact_centre):
    await MessagingChannel.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name="Support WhatsApp",
        channel_type=MessagingChannel.ChannelType.WHATSAPP,
        provider_type=MessagingChannel.ProviderType.META_CLOUD,
        status=MessagingChannel.Status.ERROR,
    )

    body = (await (await _client(organisation)).get(_home(organisation))).json()

    assert body["channels"][0]["health"] == "down"
    assert body["top_issue"]["title"] == "Support WhatsApp isn't working"
    assert body["top_issue"]["path"] == "/app/settings/messaging"


def test_top_issue_order():
    fleet = {"delta": {"escalated_rate": 12.0}, "abandoned_rate": 2.0}
    assert top_issue(fleet_=fleet, channels_=[], credits_=None, approvals=None)[
        "kind"
    ] == ("escalations_up")
    assert (
        top_issue(fleet_=fleet, channels_=[], credits_=None, approvals=2)["title"]
        == "2 approvals waiting"
    )
    quiet = {"delta": {"escalated_rate": -3.0}, "abandoned_rate": 2.0}
    assert top_issue(fleet_=quiet, channels_=[], credits_=None, approvals=0) is None


def test_today_starts_at_midnight_in_the_workspace_time_zone():
    now = datetime(2026, 12, 5, 3, 30, tzinfo=UTC)

    lagos = window("today", "Africa/Lagos", now)  # UTC+1: 04:30 local
    assert lagos.start == datetime(2026, 12, 4, 23, 0, tzinfo=UTC)
    assert lagos.buckets == 5

    new_york = window("today", "America/New_York", now)  # UTC-5: still 4 Dec
    assert new_york.start == datetime(2026, 12, 4, 5, 0, tzinfo=UTC)
    assert new_york.buckets == 23

    week = window("7d", "Africa/Lagos", now)
    assert week.start == now - timedelta(days=7)
    assert week.buckets == 7


async def test_reports_have_the_five_cards(
    organisation, contact_centre, channel_connection
):
    await _conversations(
        organisation,
        contact_centre,
        channel_connection,
        when=timezone.now() - timedelta(hours=3),
    )

    response = await (await _client(organisation)).get(
        f"/api/v1/{organisation.id}/mobile/reports?period=30d"
    )

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["fleet"]["conversations"] == 6
    assert body["fleet"]["avg_handle_seconds"] == 90
    assert len(body["fleet"]["series"]["conversations"]) == 30
    assert body["reasons"][0]["count"] == 1


async def test_billing_summary_and_invoices(
    organisation, contact_centre, channel_connection
):
    await _conversations(
        organisation, contact_centre, channel_connection, when=timezone.now()
    )
    finance = await _client(organisation, Role.FINANCE_APPROVER)

    summary = await finance.get(f"/api/v1/{organisation.id}/billing/summary")
    assert summary.status_code == 200, summary.content
    assert summary.json()["low_balance"] is True
    usage = summary.json()["usage"]
    assert len(usage) == 1 and usage[0]["conversations"] == 6

    # No billing provider linked: an honest empty list.
    empty = await finance.get(f"/api/v1/{organisation.id}/billing/invoices")
    assert empty.json() == {"available": False, "items": []}

    await factories.BillingCustomerLinkFactory.create(organisation=organisation)
    lago = AsyncMock()
    lago.__aenter__.return_value = lago
    lago.list_invoices.return_value = {
        "invoices": [
            {
                "lago_id": "inv-1",
                "number": "KORA-2026-001",
                "issuing_date": "2026-12-01",
                "total_amount_cents": 1500000,
                "currency": "NGN",
                "payment_status": "succeeded",
                "file_url": "https://lago.example/inv-1.pdf",
            }
        ]
    }

    with (
        override_settings(LAGO_API_URL="https://lago.example", LAGO_API_KEY="k"),
        patch("apps.billing.services.invoices.get_lago_client", return_value=lago),
    ):
        listed = await finance.get(f"/api/v1/{organisation.id}/billing/invoices")

    assert listed.json()["available"] is True
    assert listed.json()["items"][0]["number"] == "KORA-2026-001"
    assert listed.json()["items"][0]["file_url"].endswith(".pdf")


async def test_team_list_shows_desk_readiness(organisation):
    admin = await _client(organisation, Role.ADMIN)
    agent = await factories.AgentProfileFactory.create(organisation=organisation)

    response = await admin.get(f"/api/v1/{organisation.id}/organisations/me/users")

    assert response.status_code == 200, response.content
    rows = {row["id"]: row for row in response.json()["items"]}
    assert rows[str(agent.membership_id)]["presence"] == "offline"
    others = [row for key, row in rows.items() if key != str(agent.membership_id)]
    assert all(row["presence"] is None for row in others)


async def test_campaign_pause_and_resume(organisation):
    campaign = await factories.OutboundCampaignFactory.create(
        organisation=organisation, status=OutboundCampaign.Status.RUNNING
    )
    owner = await _client(organisation)
    base = f"/api/v1/{organisation.id}/campaigns/{campaign.id}"

    paused = await owner.post(f"{base}/pause", json={"reason": "From the phone"})
    assert paused.status_code == 200, paused.content
    assert paused.json()["status"] == "paused"

    resumed = await owner.post(f"{base}/resume")
    assert resumed.status_code == 200, resumed.content
    assert resumed.json()["status"] == "running"


async def test_home_counts_pending_approvals(organisation, interaction):
    definition = await sync_to_async(ensure_refund_definition)(organisation)
    await ActionRequest.objects.acreate(
        organisation=organisation,
        definition=definition,
        interaction=interaction,
        status=ActionRequest.Status.PENDING_APPROVAL,
        amount="5000",
        currency="NGN",
        initiated_by="user",
        correlation_id=uuid.uuid4(),
    )

    body = (await (await _client(organisation)).get(_home(organisation))).json()
    assert body["approvals_pending"] == 1
    assert json.dumps(body)  # serialisable for the phone's cache
