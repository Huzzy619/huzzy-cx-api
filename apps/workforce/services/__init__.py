"""Escalation workforce services."""

from __future__ import annotations

from django.db import IntegrityError, transaction

from apps.common.exceptions import ValidationError
from apps.common.tenancy import assert_same_organisation
from apps.identity.models import OrganisationMembership
from apps.workforce.models import AgentProfile, Team


@transaction.atomic
def create_team(*, organisation, name: str, description: str = "") -> Team:
    try:
        return Team.objects.create(
            organisation=organisation,
            name=name,
            description=description,
        )
    except IntegrityError as exc:
        raise ValidationError("A team with that name already exists.") from exc


@transaction.atomic
def create_agent_profile(
    *,
    organisation,
    membership: OrganisationMembership,
    team: Team | None,
    max_concurrent_voice: int,
) -> AgentProfile:
    if membership.role != OrganisationMembership.Role.AGENT:
        raise ValidationError(
            "Escalation profiles can only be created for the agent role."
        )
    assert_same_organisation(
        organisation=organisation,
        objects=[("membership", membership), ("team", team)],
    )
    try:
        return AgentProfile.objects.create(
            organisation=organisation,
            membership=membership,
            team=team,
            preferred_delivery=AgentProfile.DeliveryChannel.WEBRTC,
            max_concurrent_voice=max_concurrent_voice,
        )
    except IntegrityError as exc:
        raise ValidationError("This member already has an escalation profile.") from exc
