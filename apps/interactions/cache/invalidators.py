"""Clears cached conversation data when a conversation or assignment changes."""

from apps.common.cache_layer import invalidates_on
from apps.interactions.cache import analytics_changed
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    QualityEvaluation,
)


@invalidates_on(Interaction, QualityEvaluation)
def conversation_changed(row, *, deleted):
    analytics_changed(row.organisation_id)


@invalidates_on(InteractionAssignment)
def assignment_changed(assignment, *, deleted):
    # Escalation rates count conversations a person accepted.
    organisation_id = (
        Interaction.super_objects.filter(pk=assignment.interaction_id)
        .values_list("organisation_id", flat=True)
        .first()
    )
    if organisation_id:
        analytics_changed(organisation_id)
