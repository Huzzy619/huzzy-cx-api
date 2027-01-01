"""Domain caches refresh when the data behind them changes."""

from datetime import timedelta
from io import StringIO

import pytest
from asgiref.sync import async_to_sync
from django.core.management import call_command
from django.utils import timezone

from apps.common.base_repository import BaseRepository
from apps.common.cache_layer import client as cache_client
from apps.common.cache_layer import keys
from apps.contact_centres.cache import contact_centres_cache, queues_cache
from apps.contact_centres.models import ContactCentre
from apps.identity.cache import members_cache, organisation_cache
from apps.identity.models import OrganisationMembership
from apps.interactions.analytics import metrics
from apps.routing.cache import floor_cache
from apps.routing.floor_live import floor_changed
from testkit import factories
from workers.cache_tasks import audit_cache_ttls

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


class CentreRepository(BaseRepository[ContactCentre]):
    model = ContactCentre


async def test_members_list_refreshes_when_a_member_changes():
    membership = await factories.MembershipFactory.create()
    org_id = membership.organisation_id
    await members_cache.aset([], scope_id=org_id)
    membership.role = OrganisationMembership.Role.ADMIN
    await membership.asave(update_fields=["role"])
    assert await members_cache.aget(scope_id=org_id) is None


async def test_organisation_details_refresh_on_save():
    organisation = await factories.OrganisationFactory.create()
    await organisation_cache.aget_or_build(
        lambda: {
            "id": str(organisation.id),
            "name": organisation.name,
            "slug": organisation.slug,
            "status": organisation.status,
            "country_code": organisation.country_code,
            "default_timezone": organisation.default_timezone,
        },
        scope_id=organisation.id,
    )

    organisation.name = "Renamed"
    await organisation.asave(update_fields=["name"])
    assert await organisation_cache.aget(scope_id=organisation.id) is None


async def test_routing_reads_share_one_generation(organisation, contact_centre):
    await contact_centres_cache.aset([], scope_id=organisation.id)
    await queues_cache.aset([], str(contact_centre.id), scope_id=organisation.id)
    await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    assert await contact_centres_cache.aget(scope_id=organisation.id) is None
    assert (
        await queues_cache.aget(str(contact_centre.id), scope_id=organisation.id)
        is None
    )


def test_bulk_helpers_tell_the_cache(organisation, contact_centre):
    contact_centres_cache.set([], scope_id=organisation.id)
    CentreRepository().update_where({"name": "Renamed"}, organisation=organisation)
    assert contact_centres_cache.get(scope_id=organisation.id) is None

    contact_centres_cache.set([], scope_id=organisation.id)
    contact_centre.name = "Again"
    CentreRepository().bulk_update([contact_centre], ["name"])
    assert contact_centres_cache.get(scope_id=organisation.id) is None


async def _another(interaction, **fields):
    return await factories.InteractionFactory.create(
        organisation_id=interaction.organisation_id,
        contact_centre_id=interaction.contact_centre_id,
        channel_connection_id=interaction.channel_connection_id,
        **fields,
    )


async def test_past_analytics_recompute_after_a_conversation_changes(interaction):
    org_id = interaction.organisation_id
    end = timezone.now() - timedelta(days=1)
    start = end - timedelta(days=1)
    before = await metrics.summary(org_id, start, end)

    await _another(interaction, started_at=end - timedelta(hours=1))
    after = await metrics.summary(org_id, start, end)
    assert after["conversations"] == before["conversations"] + 1


async def test_live_analytics_survive_a_conversation_change(interaction):
    """Clearing them on every change kept a busy workspace recomputing."""

    org_id = interaction.organisation_id
    end = timezone.now() + timedelta(minutes=1)
    start = end - timedelta(days=1)
    before = await metrics.summary(org_id, start, end)

    await _another(interaction)
    assert await metrics.summary(org_id, start, end) == before
    # The next minute's figures do include it.
    later = await metrics.summary(org_id, start, end + timedelta(minutes=1))
    assert later["conversations"] == before["conversations"] + 1


def test_floor_snapshot_is_dropped_on_floor_changes(organisation):
    floor_cache.set({"queues": []}, scope_id=organisation.id)
    floor_changed(organisation.id)
    assert floor_cache.get(scope_id=organisation.id) is None


def test_purge_command_drops_one_organisation(organisation):
    other = async_to_sync(factories.OrganisationFactory.create)()
    contact_centres_cache.set([], scope_id=organisation.id)
    contact_centres_cache.set([], scope_id=other.id)
    out = StringIO()
    call_command("cache_purge", org=str(organisation.id), stdout=out)
    assert "Removed" in out.getvalue()
    assert contact_centres_cache.get(scope_id=organisation.id) is None
    assert contact_centres_cache.get(scope_id=other.id) == []


def test_ttl_audit_reports_keys_without_ttl():
    assert audit_cache_ttls() == 0
    cache_client.sync_client().set(f"{keys.root()}:leak", b"x")
    assert audit_cache_ttls() == 1
