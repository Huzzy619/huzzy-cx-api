"""S32: CSV audience import report, estimate, funnel, board, limits, test call."""

import json
from datetime import timedelta
from urllib.parse import urlencode

import pytest
from asgiref.sync import async_to_sync
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone

from apps.campaigns.models import (
    AudienceImport,
    CampaignContact,
    DialAttempt,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.campaigns.services.dialling.facade import create_campaign
from apps.interactions.models import Interaction
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.telephony import AcceptingDialAdapter
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "s32-campaigns-secret-at-least-32-bytes"
AUTH = {
    "AUTH_JWT_SECRET": SECRET,
    "AUTH_TOKEN_SECRET": SECRET,
    "AUTH_JWT_ALGORITHM": "HS256",
}

CSV = """phone,full_name,consent,tz,segment
+2348030000001,Ada,REF-1,Africa/Lagos,gold
+2348030000002,Bola,REF-2,Africa/Lagos,gold
+2348030000003,Chi,REF-3,Africa/Lagos,silver
+2348030000004,Dayo,REF-4,Africa/Lagos,silver
+2348030000005,Efe,REF-5,Africa/Lagos,gold
+2348030000006,Funmi,REF-6,Africa/Lagos,gold
+2348030000007,Gbenga,REF-7,Europe/London,gold
12345,Bad,REF-8,Africa/Lagos,gold
+2348030000001,Dup,REF-9,Africa/Lagos,gold
+2348030000010,NoConsent,,Africa/Lagos,gold
+2348030000011,Blocked,REF-11,Africa/Lagos,gold
"""

MAPPING = {
    "phone_number": "phone",
    "name": "full_name",
    "consent_ref": "consent",
    "time_zone": "tz",
    "custom": ["segment"],
}


@pytest.fixture(autouse=True)
def _dial_adapter(monkeypatch):
    monkeypatch.setattr(
        "apps.campaigns.services.dialling.engine._adapter_for_connection",
        lambda connection: AcceptingDialAdapter(),
    )


@pytest.fixture
def campaign(db, organisation, contact_centre, channel_connection):
    agent = async_to_sync(factories.VoiceAgentFactory.create)(
        organisation=organisation,
        contact_centre=contact_centre,
        status=VoiceAgent.Status.ACTIVE,
    )

    version = async_to_sync(factories.VoiceAgentVersionFactory.create)(
        voice_agent=agent,
        status=VoiceAgentVersion.Status.PUBLISHED,
        published_at=timezone.now(),
    )

    agent.active_version = version
    async_to_sync(agent.asave)(update_fields=["active_version"])

    return async_to_sync(create_campaign)(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        voice_agent=agent,
        name="Renewals",
    )


async def _client(organisation, role="owner"):
    member = await factories.MembershipFactory.create(
        organisation=organisation, role=role
    )
    token = await aissue_hs256_token(
        subject=str(member.user_id),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )
    return AuthenticatedTestAsyncClient(), token


def _base(organisation, campaign):
    return f"/api/v1/{organisation.id}/campaigns/{campaign.id}"


async def _upload(client, token, organisation, campaign, mapping=MAPPING):
    return await client.post(
        f"{_base(organisation, campaign)}/audience/imports",
        data={"mapping": json.dumps(mapping), "default_time_zone": "Africa/Lagos"},
        FILES={"file": SimpleUploadedFile("list.csv", CSV.encode(), "text/csv")},
        token=token,
    )


@override_settings(**AUTH)
async def test_import_reports_each_rejection_and_imports_only_valid_rows(
    db, organisation, campaign
):
    await SuppressionEntry.objects.acreate(
        organisation=organisation, phone_number="+2348030000011", reason="dnc"
    )
    client, token = await _client(organisation)
    response = await _upload(client, token, organisation, campaign)
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["total_rows"] == 11
    assert body["valid_rows"] == 7
    assert body["invalid_rows"] == 1
    assert body["duplicate_rows"] == 1
    assert body["missing_consent_rows"] == 1
    assert body["suppressed_rows"] == 1
    assert body["has_error_file"] is True

    assert {row["reason"] for row in body["report"]["rows"]} == {
        "invalid_phone",
        "duplicate",
        "missing_consent",
        "suppressed",
    }

    assert await CampaignContact.objects.filter(campaign=campaign).acount() == 0

    path = f"{_base(organisation, campaign)}/audience/imports/{body['id']}"
    errors = await client.get(f"{path}/errors.csv", token=token)
    assert errors.status_code == 200
    text = errors.content.decode()
    assert "Invalid phone number" in text and "Opted out or suppressed" in text
    assert len(text.strip().splitlines()) == 5

    committed = await client.post(
        f"{path}/commit",
        json={"name": "Renewals Q4", "consent_attested": True},
        token=token,
    )

    assert committed.status_code == 200, committed.content
    assert committed.json()["status"] == "imported"
    contacts = [c async for c in CampaignContact.objects.filter(campaign=campaign)]
    assert len(contacts) == 7
    ada = next(c for c in contacts if c.phone_number == "+2348030000001")
    assert ada.attributes == {"segment": "gold", "name": "Ada"}
    assert ada.consent_purpose == campaign.purpose
    again = await client.post(
        f"{path}/commit", json={"consent_attested": True}, token=token
    )
    assert again.status_code == 400


@override_settings(**AUTH)
async def test_import_requires_phone_mapping_and_tenancy(db, organisation, campaign):
    client, token = await _client(organisation)
    bad = await _upload(
        client, token, organisation, campaign, mapping={"name": "full_name"}
    )
    assert bad.status_code == 400
    other = await factories.OrganisationFactory.create()
    outsider, outsider_token = await _client(other)
    hidden = await outsider.post(
        f"/api/v1/{other.id}/campaigns/{campaign.id}/audience/imports",
        data={"mapping": json.dumps(MAPPING)},
        FILES={"file": SimpleUploadedFile("list.csv", CSV.encode(), "text/csv")},
        token=outsider_token,
    )

    assert hidden.status_code == 404
    assert await AudienceImport.objects.acount() == 0


@override_settings(LAGO_WALLET_RATE_AMOUNT="2.5", **AUTH)
async def test_estimate_gives_credits_and_naira(db, organisation, campaign):
    client, token = await _client(organisation)
    upload = (await _upload(client, token, organisation, campaign)).json()
    await client.post(
        f"{_base(organisation, campaign)}/audience/imports/{upload['id']}/commit",
        json={"consent_attested": True},
        token=token,
    )

    response = await client.get(
        f"{_base(organisation, campaign)}/estimate", token=token
    )
    assert response.status_code == 200
    body = response.json()
    # 8 eligible (the suppression wasn't created in this test) x 3 min x 10 credits.
    assert body["eligible_contacts"] == 8
    assert body["expected_credits"] == 8 * 3 * 10
    assert body["expected_ngn"] == "600.00"
    assert body["pricing_status"] == "provisional"
    zones = {w["time_zone"]: w for w in body["windows"]}
    assert zones["Africa/Lagos"]["contacts"] == 7
    assert "local_time" in zones["Europe/London"]


@override_settings(**AUTH)
async def test_limits_patch_validates_window(db, organisation, campaign):
    client, token = await _client(organisation)
    path = f"{_base(organisation, campaign)}/limits"
    ok = await client.patch(
        path,
        json={
            "contact_hours_start": "08:00:00",
            "contact_hours_end": "18:30:00",
            "max_concurrent_calls": 4,
        },
        token=token,
    )

    assert ok.status_code == 200
    assert ok.json()["max_concurrent_calls"] == 4

    bad = await client.patch(
        path,
        json={"contact_hours_start": "19:00:00", "contact_hours_end": "09:00:00"},
        token=token,
    )

    assert bad.status_code == 400


@override_settings(**AUTH)
async def test_funnel_counts_and_board_columns(
    db, organisation, campaign, contact_centre
):
    now = timezone.now()
    contacts = [
        await CampaignContact.objects.acreate(
            organisation=organisation,
            campaign=campaign,
            phone_number=f"+23480400000{i:02d}",
            consent_ref="r",
            consent_at=now - timedelta(days=1),
            consent_purpose=campaign.purpose,
            time_zone="Africa/Lagos",
        )
        for i in range(4)
    ]

    resolved = await Interaction.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        channel=Interaction.Channel.VOICE,
        direction=Interaction.Direction.OUTBOUND,
        status="completed",
        disposition_code="resolved",
    )

    await DialAttempt.objects.acreate(
        organisation=organisation,
        campaign=campaign,
        campaign_contact=contacts[0],
        status="completed",
        connected_at=now,
        interaction=resolved,
    )

    await DialAttempt.objects.acreate(
        organisation=organisation,
        campaign=campaign,
        campaign_contact=contacts[1],
        status="connected",
        connected_at=now,
    )

    await DialAttempt.objects.acreate(
        organisation=organisation,
        campaign=campaign,
        campaign_contact=contacts[2],
        status="failed",
    )

    client, token = await _client(organisation)
    funnel = (
        await client.get(f"{_base(organisation, campaign)}/funnel", token=token)
    ).json()
    assert (
        funnel["contacts"],
        funnel["dialled"],
        funnel["reached"],
        funnel["completed"],
        funnel["resolved"],
    ) == (4, 3, 2, 1, 1)

    assert {"code": "resolved", "count": 1} in funnel["by_disposition"]

    detail = await client.get(
        f"{_base(organisation, campaign)}/contacts/{contacts[0].id}", token=token
    )
    assert detail.json()["attempts"][0]["disposition"] == "resolved"

    board = await client.get(
        f"/api/v1/{organisation.id}/campaigns/board?"
        + urlencode({"q": "renew", "page_size": 10}),
        token=token,
    )

    assert board.status_code == 200
    row = board.json()["items"][0]
    assert board.json()["count"] == 1
    assert (row["audience_size"], row["dialled"], row["reached"]) == (4, 3, 2)
    assert row["agent_name"]
    assert row["agent_version"] is not None
    empty = await client.get(
        f"/api/v1/{organisation.id}/campaigns/board?{urlencode({'q': 'zzz'})}",
        token=token,
    )
    assert empty.json()["count"] == 0


@override_settings(**AUTH)
async def test_test_call_dials_self_without_touching_results(
    db, organisation, campaign
):
    client, token = await _client(organisation)
    response = await client.post(
        f"{_base(organisation, campaign)}/test-call",
        json={"phone_number": "+2348099999999"},
        token=token,
    )

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "dialing"
    attempt = await DialAttempt.objects.aget(pk=body["attempt_id"])
    assert attempt.campaign_id is None
    assert await DialAttempt.objects.filter(campaign=campaign).acount() == 0

    bad = await client.post(
        f"{_base(organisation, campaign)}/test-call",
        json={"phone_number": "12"},
        token=token,
    )

    assert bad.status_code == 422 or bad.status_code == 400
    agent_client, agent_token = await _client(organisation, role="agent")
    denied = await agent_client.post(
        f"{_base(organisation, campaign)}/test-call",
        json={"phone_number": "+2348099999999"},
        token=agent_token,
    )

    assert denied.status_code == 403
    assert campaign.status == OutboundCampaign.Status.DRAFT
