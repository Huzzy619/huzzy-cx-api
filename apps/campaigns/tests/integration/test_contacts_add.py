"""Audience template download, template round trip, and single-contact add/remove."""

import pytest
from asgiref.sync import async_to_sync
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.campaigns.models import (
    CampaignAudience,
    CampaignContact,
    ContactPreference,
    DialAttempt,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.campaigns.services.audience import columns as audience_columns
from apps.campaigns.services.dialling.facade import create_campaign
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "contacts-add-secret-at-least-32-bytes!"
AUTH = {
    "AUTH_JWT_SECRET": SECRET,
    "AUTH_TOKEN_SECRET": SECRET,
    "AUTH_JWT_ALGORITHM": "HS256",
}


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


def _contact(**overrides):
    body = {
        "phone_number": "0803 000 0001",
        "name": "Ada Obi",
        "consent_ref": "FORM-1",
        "time_zone": "Africa/Lagos",
        "consent_attested": True,
    }

    body.update(overrides)
    return body


# --- template ---------------------------------------------------------------


@override_settings(**AUTH)
async def test_template_csv_and_columns_are_served(db, organisation):
    client, token = await _client(organisation, role="qa")
    base = f"/api/v1/{organisation.id}/campaigns/audience-template"
    response = await client.get(f"{base}.csv", token=token)
    assert response.status_code == 200, response.content
    assert response["Content-Type"].startswith("text/csv")
    assert "attachment" in response["Content-Disposition"]
    assert response.content.decode() == audience_columns.template_csv()

    columns = await client.get(base, token=token)
    assert columns.status_code == 200
    assert columns.json() == audience_columns.columns_body()


@override_settings(**AUTH)
async def test_filled_template_imports_without_mapping_and_skips_example(
    db, organisation, campaign
):
    template = audience_columns.template_csv()
    filled = template + (
        "+2348030000001,Ada,REF-1,2026-01-10,Africa/Lagos\n+2348030000002,,REF-2,,\n"
    )
    client, token = await _client(organisation)
    response = await client.post(
        f"{_base(organisation, campaign)}/audience/imports",
        data={"mapping": "{}", "default_time_zone": "Africa/Lagos"},
        FILES={"file": SimpleUploadedFile("t.csv", filled.encode(), "text/csv")},
        token=token,
    )

    assert response.status_code == 201, response.content
    body = response.json()
    assert body["total_rows"] == 2
    assert body["valid_rows"] == 2
    assert body["report"]["example_rows_skipped"] == 1
    assert body["report"]["consent_at_source"] == "column"
    assert body["mapping"]["phone_number"] == "phone_number"


# --- single add -------------------------------------------------------------


@override_settings(**AUTH)
async def test_add_one_contact_normalises_and_joins_manual_audience(
    db, organisation, campaign
):
    client, token = await _client(organisation)
    url = f"{_base(organisation, campaign)}/contacts"
    response = await client.post(url, json=_contact(), token=token)
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["phone_number"] == "+2348030000001"
    assert body["attributes"] == {"name": "Ada Obi"}
    assert body["consent_purpose"] == campaign.purpose

    second = await client.post(
        url, json=_contact(phone_number="+2348030000002", name=""), token=token
    )
    assert second.status_code == 201, second.content
    audiences = [a async for a in CampaignAudience.objects.filter(campaign=campaign)]
    assert len(audiences) == 1
    assert audiences[0].source_reference == "manual"
    assert audiences[0].total_contacts == 2
    assert audiences[0].consent_attested is True
    assert (
        await AuditEvent.objects.filter(action="campaign.contact_added").acount() == 2
    )


@override_settings(**AUTH)
async def test_add_rejects_existing_number_with_conflict(db, organisation, campaign):
    client, token = await _client(organisation)
    url = f"{_base(organisation, campaign)}/contacts"
    assert (await client.post(url, json=_contact(), token=token)).status_code == 201
    again = await client.post(
        url, json=_contact(phone_number="+234 803 000 0001"), token=token
    )
    assert again.status_code == 409
    assert "already in this campaign" in again.json()["detail"]
    assert again.json()["field"] == "phone_number"
    assert again.json()["code"] == "duplicate_contact"
    assert await CampaignContact.objects.filter(campaign=campaign).acount() == 1


@pytest.mark.parametrize(
    ("overrides", "message", "field"),
    [
        ({"phone_number": "12345"}, "valid phone number", "phone_number"),
        ({"consent_ref": ""}, "consent reference", "consent_ref"),
        ({"consent_at": "2999-01-01"}, "consent date", "consent_at"),
        ({"consent_at": "not a date"}, "consent date", "consent_at"),
        ({"time_zone": "Mars/Base"}, "time zone", "time_zone"),
        ({"consent_attested": False}, "Confirm", "consent_attested"),
    ],
)
@override_settings(**AUTH)
async def test_add_validates_like_the_importer(
    db, organisation, campaign, overrides, message, field
):
    client, token = await _client(organisation)
    response = await client.post(
        f"{_base(organisation, campaign)}/contacts",
        json=_contact(**overrides),
        token=token,
    )

    assert response.status_code == 400, response.content
    assert message.lower() in response.json()["detail"].lower()
    assert response.json()["field"] == field
    assert await CampaignContact.objects.filter(campaign=campaign).acount() == 0


@override_settings(**AUTH)
async def test_add_refuses_opted_out_and_suppressed(db, organisation, campaign):
    await SuppressionEntry.objects.acreate(
        organisation=organisation, phone_number="+2348030000001", reason="dnc"
    )
    await ContactPreference.objects.acreate(
        organisation=organisation, phone_number="+2348030000002", allow_calls=False
    )
    client, token = await _client(organisation)
    url = f"{_base(organisation, campaign)}/contacts"
    for phone in ("+2348030000001", "+2348030000002"):
        response = await client.post(
            url, json=_contact(phone_number=phone), token=token
        )
        assert response.status_code == 400
        assert "opted out" in response.json()["detail"]


@override_settings(**AUTH)
async def test_add_only_while_draft_or_approved_and_needs_edit_role(
    db, organisation, campaign
):
    viewer, viewer_token = await _client(organisation, role="supervisor")
    url = f"{_base(organisation, campaign)}/contacts"
    assert (
        await viewer.post(url, json=_contact(), token=viewer_token)
    ).status_code == 403
    await OutboundCampaign.objects.filter(pk=campaign.pk).aupdate(
        status=OutboundCampaign.Status.RUNNING
    )
    client, token = await _client(organisation)
    response = await client.post(url, json=_contact(), token=token)
    assert response.status_code == 400
    assert "draft or approved" in response.json()["detail"]


# --- remove -----------------------------------------------------------------


@override_settings(**AUTH)
async def test_remove_contact_before_any_call(db, organisation, campaign):
    client, token = await _client(organisation)
    url = f"{_base(organisation, campaign)}/contacts"
    created = (await client.post(url, json=_contact(), token=token)).json()
    removed = await client.delete(f"{url}/{created['id']}", token=token)
    assert removed.status_code == 204, removed.content
    assert await CampaignContact.objects.filter(campaign=campaign).acount() == 0
    audience = await CampaignAudience.objects.aget(campaign=campaign)
    assert audience.total_contacts == 0
    # The number can be added again afterwards.
    assert (await client.post(url, json=_contact(), token=token)).status_code == 201


@override_settings(**AUTH)
async def test_remove_refuses_contacts_already_called(db, organisation, campaign):
    client, token = await _client(organisation)
    url = f"{_base(organisation, campaign)}/contacts"
    created = (await client.post(url, json=_contact(), token=token)).json()
    await DialAttempt.objects.acreate(
        organisation=organisation,
        campaign=campaign,
        campaign_contact_id=created["id"],
        status=DialAttempt.Status.COMPLETED,
    )

    response = await client.delete(f"{url}/{created['id']}", token=token)
    assert response.status_code == 400
    assert "already been called" in response.json()["detail"]
