"""Approvals build only the page on screen, however long the list is."""

import uuid

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.actions.models import ActionRequest, ApprovalDecision
from apps.actions.services.approvals import ListActionsService
from apps.actions.services.policy import ensure_refund_definition
from apps.actions.utils import Viewer
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


async def _requests(organisation, interaction, user, count):
    definition = await sync_to_async(ensure_refund_definition)(organisation)
    return await ActionRequest.objects.abulk_create(
        [
            ActionRequest(
                organisation=organisation,
                interaction=interaction,
                definition=definition,
                initiator_user=user,
                amount=n,
                currency="NGN",
                status=ActionRequest.Status.PENDING_APPROVAL,
                correlation_id=uuid.uuid4(),
                policy_snapshot={"roles": ["supervisor"]},
            )
            for n in range(count)
        ]
    )


async def _approvals(organisation, interaction):
    starter = await factories.UserFactory.create(full_name="Ada Obi")
    decider = await factories.UserFactory.create()
    rows = await _requests(organisation, interaction, starter, 30)
    await ApprovalDecision.objects.acreate(
        request=rows[-1],
        approver=decider,
        role="supervisor",
        decision="approve",
        decided_at=timezone.now(),
    )

    approvals = await ListActionsService(
        organisation_id=organisation.id,
        status="pending",
        viewer=Viewer(user_id=str(decider.pk), role="supervisor"),
    ).process()

    return rows, approvals


async def _place():
    organisation = await factories.OrganisationFactory.create()
    centre = await factories.ContactCentreFactory.create(organisation=organisation)
    channel = await factories.ChannelConnectionFactory.create(
        organisation=organisation, contact_centre=centre
    )
    interaction = await factories.InteractionFactory.create(
        organisation=organisation, contact_centre=centre, channel_connection=channel
    )

    return organisation, interaction


def test_a_page_costs_the_same_for_any_list():
    # Sync test: queries are only captured outside the event loop.
    rows, approvals = async_to_sync(_approvals)(*async_to_sync(_place)())
    assert async_to_sync(approvals.total)() == 30

    with CaptureQueriesContext(connection) as queries:
        page = async_to_sync(approvals.slice)(0, 20)

    assert len(page) == 20
    assert len(queries) == 3  # the page, who decided, who asked
    assert {row["initiator_name"] for row in page} == {"Ada Obi"}
    everyone = async_to_sync(approvals.slice)(0, 30)
    waiting = {row["id"]: row["awaiting_me"] for row in everyone}
    assert waiting.pop(str(rows[-1].id)) is False  # already decided by the viewer
    assert set(waiting.values()) == {True}
