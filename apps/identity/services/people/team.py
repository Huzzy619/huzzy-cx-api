"""Organisation settings updates and live desk presence for the team list."""

from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email

from apps.common.base_service import BaseService
from apps.common.exceptions import ValidationError
from apps.identity.schemas import OrganisationUpdate
from apps.organisations.models import Organisation
from apps.organisations.repositories import organisation_repository


async def desk_presence(*, organisation_id) -> dict[str, str]:
    """Presence now for each membership with an active desk profile (M11 Team)."""

    from apps.agents.presence import get_presence
    from apps.workforce.repositories import agent_profile_repository

    agents = await agent_profile_repository.active_for_organisation(organisation_id)

    return {
        str(agent.membership_id): str(
            await get_presence(organisation_id=organisation_id, agent_id=agent.id)
        )
        for agent in agents
    }


class UpdateOrganisationService(BaseService):
    def __init__(self, *, organisation_id: Any, payload: OrganisationUpdate):
        self.organisation_id = organisation_id
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any) -> Organisation:
        """Save the organisation details that were sent.

        An empty billing email clears it.
        """

        payload = self.payload
        organisation = await organisation_repository.aget(id=self.organisation_id)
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
