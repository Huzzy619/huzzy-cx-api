"""Self-tests for testkit.async_factory against the pinned factory-boy."""

from __future__ import annotations

import pytest

from apps.contact_centres.models import ContactCentre
from apps.organisations.models import Organisation
from testkit import factories
from testkit.async_factory import AsyncFactory

pytestmark = [pytest.mark.unit, pytest.mark.django_db]


class SlugOrganisationFactory(AsyncFactory):
    class Meta:
        model = Organisation
        django_get_or_create = ("slug",)

    name = "Shared"
    slug = "shared-org"


async def test_subfactory_chain_shares_parent_instance():
    interaction = await factories.InteractionFactory.create()

    assert interaction.pk
    assert interaction.contact_centre.organisation_id == interaction.organisation_id
    assert interaction.channel_connection.organisation_id == interaction.organisation_id
    assert interaction.channel_connection.contact_centre_id == (
        interaction.contact_centre_id
    )
    assert await Organisation.objects.acount() == 1


async def test_explicit_parent_overrides_subfactory():
    organisation = await factories.OrganisationFactory.create()

    queue = await factories.QueueFactory.create(organisation=organisation)

    assert queue.organisation_id == organisation.id
    assert queue.contact_centre.organisation_id == organisation.id


async def test_django_get_or_create_returns_existing_row():
    first = await SlugOrganisationFactory.create()
    second = await SlugOrganisationFactory.create(name="Ignored")

    assert first.pk == second.pk
    assert await Organisation.objects.filter(slug="shared-org").acount() == 1


async def test_create_batch():
    centres = await factories.ContactCentreFactory.create_batch(3)

    assert len({centre.pk for centre in centres}) == 3
    assert await ContactCentre.objects.acount() == 3


async def test_custom_async_create_hooks():
    user = await factories.UserFactory.create(password="s3cret-pass")
    agent = await factories.AgentProfileFactory.create()

    assert await user.acheck_password("s3cret-pass")
    assert agent.membership.organisation_id == agent.organisation_id


async def test_build_does_not_persist():
    organisation = await factories.OrganisationFactory.build()

    assert organisation.pk is not None
    assert not await Organisation.objects.filter(pk=organisation.pk).aexists()


def test_sync_call_bridge_for_sync_tests():
    centre = factories.ContactCentreFactory()

    assert ContactCentre.objects.filter(pk=centre.pk).exists()


async def test_sync_call_bridge_refuses_inside_event_loop():
    with pytest.raises(RuntimeError):
        factories.OrganisationFactory()
