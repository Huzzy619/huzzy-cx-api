"""Small helpers for identity HTTP views."""

from typing import Any

from apps.identity.models import OrganisationMembership
from apps.identity.schemas import MembershipOut
from apps.organisations.models import Organisation


def organisation_body(organisation: Organisation) -> dict[str, Any]:
    return {
        "id": str(organisation.id),
        "name": organisation.name,
        "slug": organisation.slug,
        "status": organisation.status,
        "country_code": organisation.country_code,
        "default_timezone": organisation.default_timezone,
        "billing_email": organisation.billing_email,
    }


def membership_out(
    membership: OrganisationMembership, *, token: str | None = None
) -> MembershipOut:
    return MembershipOut(
        id=str(membership.id),
        email=membership.user.email,
        full_name=membership.user.full_name,
        role=membership.role,
        status=membership.status,
        joined_at=membership.joined_at.isoformat() if membership.joined_at else None,
        invitation_token=token,
    )
