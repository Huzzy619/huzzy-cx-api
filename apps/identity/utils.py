"""Small helpers for identity HTTP views."""

from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email

from apps.common.exceptions import ValidationError
from apps.identity.models import OrganisationMembership
from apps.identity.schemas import MembershipOut, OrganisationUpdate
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


async def desk_presence(*, organisation_id) -> dict[str, str]:
    """Presence now for each membership with an active desk profile (M11 Team)."""

    from apps.agents.presence import get_presence
    from apps.workforce.models import AgentProfile

    return {
        str(agent.membership_id): str(
            await get_presence(organisation_id=organisation_id, agent_id=agent.id)
        )
        async for agent in AgentProfile.objects.filter(
            organisation_id=organisation_id, status=AgentProfile.Status.ACTIVE
        )
    }


async def apply_organisation_update(
    organisation_id: Any, payload: OrganisationUpdate
) -> Organisation:
    organisation = await Organisation.objects.aget(id=organisation_id)
    fields: list[str] = []
    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise ValidationError("Name is required.")
        organisation.name = name
        fields.append("name")
    if payload.country_code is not None:
        code = payload.country_code.strip().upper()
        if len(code) != 2:
            raise ValidationError("Country code must be two letters.")
        organisation.country_code = code
        fields.append("country_code")
    if payload.default_timezone is not None:
        zone = payload.default_timezone.strip()
        if not zone:
            raise ValidationError("Timezone is required.")
        organisation.default_timezone = zone
        fields.append("default_timezone")
    if payload.billing_email is not None:
        billing_email = payload.billing_email.strip().lower()
        if billing_email:
            try:
                validate_email(billing_email)
            except DjangoValidationError as exc:
                raise ValidationError("Enter a valid billing email.") from exc
        organisation.billing_email = billing_email
        fields.append("billing_email")
    if fields:
        await organisation.asave(update_fields=[*fields, "updated_at"])
    return organisation
