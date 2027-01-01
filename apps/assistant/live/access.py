"""Who may follow a live conversation (ASK-CI-41, AK06 §9): floor readers who
may read transcripts, and the person handling it."""

from apps.common.permissions import Permission
from apps.common.security import SecurityContext
from apps.interactions.analytics.metrics import HANDLED
from apps.interactions.models import Interaction, InteractionAssignment

TRANSCRIPTS_READ = Permission.INTERACTIONS_RECORD


def watches_the_floor(principal: SecurityContext) -> bool:
    return principal.has_permission(Permission.FLOOR_READ) and principal.has_permission(
        TRANSCRIPTS_READ
    )


async def handles(principal: SecurityContext, interaction_id) -> bool:
    if not principal.membership_id:
        return False
    return await InteractionAssignment.objects.filter(
        interaction_id=interaction_id,
        agent__membership_id=principal.membership_id,
        status__in=HANDLED,
    ).aexists()


async def can_follow(principal: SecurityContext, interaction_id) -> bool:
    in_organisation = await Interaction.objects.filter(
        id=interaction_id, organisation_id=principal.organisation_id
    ).aexists()
    if not in_organisation:
        return False

    return watches_the_floor(principal) or await handles(principal, interaction_id)
