"""Integration tests for the human-handoff reservation pipeline.

These prove that a handoff reserves a specific available agent, that acceptance
routes the interaction, and that a declined or timed-out offer retries the next
candidate rather than claiming a transfer that never happened.
"""

from __future__ import annotations

import pytest

from apps.agents.presence import PresenceStatus, set_presence
from apps.interactions.models import Interaction, InteractionAssignment
from apps.routing.services import (
    accept_assignment,
    reject_assignment,
    request_human_handoff,
    timeout_assignment,
)
from apps.workforce.models import AgentProfile
from testkit import factories

pytestmark = pytest.mark.integration


async def _make_available_agent(*, organisation, queue, enabled=True):
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    await factories.AgentQueueMembershipFactory.create(
        organisation=organisation, agent=agent, queue=queue
    )
    await set_presence(
        organisation_id=organisation.id,
        agent_id=agent.id,
        status=PresenceStatus.AVAILABLE if enabled else PresenceStatus.OFFLINE,
    )
    return agent


@pytest.fixture
def queue(db, organisation, contact_centre):
    return factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre
    )


@pytest.fixture
def interaction(db, organisation, contact_centre, channel_connection):
    return factories.InteractionFactory(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
    )


async def test_handoff_reserves_available_agent(db, interaction, queue, organisation):
    agent = await _make_available_agent(organisation=organisation, queue=queue)

    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)

    assert outcome.status == "AGENT_RESERVED"
    assert outcome.reserved_agent_id == agent.id
    assert outcome.assignment_id is not None

    assignment = await InteractionAssignment.objects.aget(pk=outcome.assignment_id)
    assert assignment.status == InteractionAssignment.Status.OFFERED
    assert assignment.agent_id == agent.id


async def test_handoff_without_present_agent_reports_unavailable(
    db, interaction, queue, organisation
):
    await _make_available_agent(organisation=organisation, queue=queue, enabled=False)

    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)

    assert outcome.status == "OVERFLOW"
    assert outcome.assignment_id is None
    assert outcome.fallback_message


async def test_accepting_assignment_routes_interaction(
    db, interaction, queue, organisation
):
    agent = await _make_available_agent(organisation=organisation, queue=queue)
    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    assignment = await InteractionAssignment.objects.aget(pk=outcome.assignment_id)

    accepted = await accept_assignment(assignment=assignment, agent=agent)

    assert accepted.status == InteractionAssignment.Status.ACCEPTED
    await interaction.arefresh_from_db()
    assert interaction.assigned_agent_id == agent.id
    assert interaction.status == Interaction.Status.IN_PROGRESS


async def test_rejecting_assignment_retries_next_agent(
    db, interaction, queue, organisation
):
    first = await _make_available_agent(organisation=organisation, queue=queue)
    second = await _make_available_agent(organisation=organisation, queue=queue)

    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    assignment = await InteractionAssignment.objects.aget(pk=outcome.assignment_id)
    reserved_first = assignment.agent_id
    other = second if reserved_first == first.id else first

    await reject_assignment(assignment=assignment, reason="busy")

    await assignment.arefresh_from_db()
    assert assignment.status == InteractionAssignment.Status.REJECTED
    # A fresh offer went to the other agent.
    retry = await InteractionAssignment.objects.filter(
        interaction=interaction, status=InteractionAssignment.Status.OFFERED
    ).afirst()
    assert retry is not None
    assert retry.agent_id == other.id


async def test_timeout_retries_next_agent(db, interaction, queue, organisation):
    first = await _make_available_agent(organisation=organisation, queue=queue)
    second = await _make_available_agent(organisation=organisation, queue=queue)

    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    assignment = await InteractionAssignment.objects.aget(pk=outcome.assignment_id)
    other = second if assignment.agent_id == first.id else first

    await timeout_assignment(assignment=assignment)

    await assignment.arefresh_from_db()
    assert assignment.status == InteractionAssignment.Status.TIMED_OUT
    retry = await InteractionAssignment.objects.filter(
        interaction=interaction, status=InteractionAssignment.Status.OFFERED
    ).afirst()
    assert retry is not None and retry.agent_id == other.id


async def test_capacity_prevents_double_reservation(
    db, interaction, queue, organisation, contact_centre, channel_connection
):
    agent = await _make_available_agent(organisation=organisation, queue=queue)
    agent.max_concurrent_voice = 1
    await agent.asave(update_fields=["max_concurrent_voice"])

    first = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    assert first.status == "AGENT_RESERVED"

    second_interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
    )
    second = await request_human_handoff(
        interaction=second_interaction, queue_id=queue.id
    )
    assert second.status == "OVERFLOW"
    assert second.reserved_agent_id is None


async def test_disabled_agent_is_never_reserved(db, interaction, queue, organisation):
    agent = await _make_available_agent(organisation=organisation, queue=queue)
    agent.status = AgentProfile.Status.DISABLED
    await agent.asave(update_fields=["status"])

    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    assert outcome.status == "OVERFLOW"
