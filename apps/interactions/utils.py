"""Small helpers for interaction HTTP views."""

from typing import Any

from ninja.errors import HttpError

from apps.common.permissions import Permission
from apps.common.security import SecurityContext
from apps.interactions.schemas import InteractionCreatedOut


def require_service(request: Any) -> SecurityContext:
    context = request.auth
    if context is None or not context.is_service or context.role != "service_account":
        raise HttpError(403, "Service credentials required.")

    return context


def created_interaction_out(interaction: Any) -> InteractionCreatedOut:
    return InteractionCreatedOut(
        id=interaction.id,
        status=interaction.status,
        correlation_id=interaction.correlation_ref,
        organisation_id=interaction.organisation_id,
        channel=interaction.channel,
        direction=interaction.direction,
    )


def organisation_id(request: Any):
    return request.auth.organisation_id


def can_read_interaction(principal) -> bool:
    return principal.has_permission(
        Permission.INTERACTIONS_READ_QUEUE
    ) or principal.has_permission(Permission.INTERACTIONS_READ_ASSIGNED)
