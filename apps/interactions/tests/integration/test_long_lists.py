"""Search and the total stay right now that long lists are not read in full."""

import pytest

from apps.customers.models import CustomerIdentifier
from apps.interactions import cache
from apps.interactions.repositories import interaction_repository
from apps.interactions.services.reading import access
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


async def _conversation(organisation, contact_centre, channel_connection, customer):
    return await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        customer=customer,
    )


async def test_search_finds_name_reference_and_exact_phone_once(
    organisation, contact_centre, channel_connection
):
    ada = await factories.CustomerFactory.create(
        organisation=organisation,
        display_name="Ada 100% Obi",
        external_reference="CRM-7",
    )

    other = await factories.CustomerFactory.create(
        organisation=organisation, display_name="Someone else", external_reference="X"
    )

    for value in ("+2348030000001", "+2348030000002"):
        await CustomerIdentifier.objects.acreate(
            organisation=organisation,
            customer=ada,
            identifier_type="phone",
            normalized_value=value,
        )

    place = (organisation, contact_centre, channel_connection)
    hers = [(await _conversation(*place, ada)).id for _ in range(2)]
    await _conversation(*place, other)

    async def found(term):
        rows = await interaction_repository.for_organisation(organisation.id, q=term)
        return sorted([row.id async for row in rows])

    for term in ("ada", "100%", "crm-7", "+2348030000002", " Obi "):
        assert await found(term) == sorted(hers), term

    assert await found("+23480300000") == []  # a phone must match exactly
    stranger = await factories.OrganisationFactory.create()
    rows = await interaction_repository.for_organisation(stranger.id, q="ada")
    assert await rows.acount() == 0


async def test_only_a_long_list_reuses_its_total(
    monkeypatch, organisation, contact_centre, channel_connection
):
    place = (organisation, contact_centre, channel_connection)
    customer = await factories.CustomerFactory.create(organisation=organisation)

    async def total():
        service = access.PageInteractionsService(organisation.id, None)
        return await (await service.process()).total()

    await _conversation(*place, customer)
    assert await total() == 1
    await _conversation(*place, customer)
    assert await total() == 2  # short lists are always exact

    assert cache.COUNT_CACHED_FROM > 1000
    monkeypatch.setattr(access, "COUNT_CACHED_FROM", 2)
    assert await total() == 2
    await _conversation(*place, customer)
    assert await total() == 2  # kept for a few seconds
