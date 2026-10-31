"""Integration tests for the human-handoff reservation pipeline.

These prove that a handoff reserves a specific available agent, that acceptance
routes the interaction, and that a declined or timed-out offer retries the next
candidate rather than claiming a transfer that never happened.
"""

from __future__ import annotations

import pytest

from apps.agents.presence import PresenceStatus, set_presence
from apps.workforce.models import AgentProfile
from apps.interactions.models import Interaction, InteractionAssignment
from apps.routing.services import (
    accept_assignment,
    reject_assignment,
    request_human_handoff,
    timeout_assignment,
)
from testkit import factories

pytestmark = pytest.mark.integration


def _make_available_agent(*, organisation, queue, enabled=True):
    agent = factories.AgentProfileFactory(organisation=organisation)
    factories.AgentQueueMembershipFactory(
        organisation=organisation, agent=agent, queue=queue
    )
    set_presence(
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


def test_handoff_reserves_available_agent(db, interaction, queue, organisation):
    agent = _make_available_agent(organisation=organisation, queue=queue)

    outcome = request_human_handoff(interaction=interaction, queue_id=queue.id)

    assert outcome.status == "requested"
    assert outcome.reserved_agent_id == agent.id
    assert outcome.assignment_id is not None

    assignment = InteractionAssignment.objects.get(pk=outcome.assignment_id)
    assert assignment.status == InteractionAssignment.Status.OFFERED
    assert assignment.agent_id == agent.id


def test_handoff_without_present_agent_reports_unavailable(
    db, interaction, queue, organisation
):
    _make_available_agent(organisation=organisation, queue=queue, enabled=False)

    outcome = request_human_handoff(interaction=interaction, queue_id=queue.id)

    assert outcome.status == "no_agent_available"
    assert outcome.assignment_id is None
    assert outcome.fallback_message


def test_accepting_assignment_routes_interaction(db, interaction, queue, organisation):
    agent = _make_available_agent(organisation=organisation, queue=queue)
    outcome = request_human_handoff(interaction=interaction, queue_id=queue.id)
    assignment = InteractionAssignment.objects.get(pk=outcome.assignment_id)

    accepted = accept_assignment(assignment=assignment, agent=agent)

    assert accepted.status == InteractionAssignment.Status.ACCEPTED
    interaction.refresh_from_db()
    assert interaction.assigned_agent_id == agent.id
    assert interaction.status == Interaction.Status.RINGING


def test_rejecting_assignment_retries_next_agent(db, interaction, queue, organisation):
    first = _make_available_agent(organisation=organisation, queue=queue)
    second = _make_available_agent(organisation=organisation, queue=queue)

    outcome = request_human_handoff(interaction=interaction, queue_id=queue.id)
    assignment = InteractionAssignment.objects.get(pk=outcome.assignment_id)
    reserved_first = assignment.agent_id
    other = second if reserved_first == first.id else first

    reject_assignment(assignment=assignment, reason="busy")

    assignment.refresh_from_db()
    assert assignment.status == InteractionAssignment.Status.REJECTED
    # A fresh offer went to the other agent.
    retry = InteractionAssignment.objects.filter(
        interaction=interaction, status=InteractionAssignment.Status.OFFERED
    ).first()
    assert retry is not None
    assert retry.agent_id == other.id


def test_timeout_retries_next_agent(db, interaction, queue, organisation):
    first = _make_available_agent(organisation=organisation, queue=queue)
    second = _make_available_agent(organisation=organisation, queue=queue)

    outcome = request_human_handoff(interaction=interaction, queue_id=queue.id)
    assignment = InteractionAssignment.objects.get(pk=outcome.assignment_id)
    other = second if assignment.agent_id == first.id else first

    timeout_assignment(assignment=assignment)

    assignment.refresh_from_db()
    assert assignment.status == InteractionAssignment.Status.TIMED_OUT
    retry = InteractionAssignment.objects.filter(
        interaction=interaction, status=InteractionAssignment.Status.OFFERED
    ).first()
    assert retry is not None and retry.agent_id == other.id


def test_capacity_prevents_double_reservation(db, interaction, queue, organisation):
    agent = _make_available_agent(organisation=organisation, queue=queue)
    agent.max_concurrent_voice = 1
    agent.save(update_fields=["max_concurrent_voice"])

    first = request_human_handoff(interaction=interaction, queue_id=queue.id)
    assert first.status == "requested"

    second_interaction = factories.InteractionFactory(
        organisation=organisation,
        contact_centre=queue.contact_centre,
        channel_connection=interaction.channel_connection,
    )
    second = request_human_handoff(
        interaction=second_interaction, queue_id=queue.id
    )
    assert second.status == "no_agent_available"
    assert second.reserved_agent_id is None


def test_disabled_agent_is_never_reserved(db, interaction, queue, organisation):
    agent = _make_available_agent(organisation=organisation, queue=queue)
    agent.status = AgentProfile.Status.DISABLED
    agent.save(update_fields=["status"])

    outcome = request_human_handoff(interaction=interaction, queue_id=queue.id)
    assert outcome.status == "no_agent_available"
