"""Whether Ask Kora may make changes for a user (ASK-PLAN-52).

The organisation setting "Allow Ask Kora to make changes" turns write tools
off for everyone; ``write_roles`` says which roles may use them. Checked when
tools are offered, when a plan is approved, and again when each step runs.
"""

from typing import Any

from apps.assistant.models import AssistantSettings, default_write_roles
from apps.common.base_service import BaseService
from apps.common.exceptions import PermissionDeniedError
from apps.common.security import SecurityContext

ROLES = ("owner", "admin", "supervisor", "agent", "qa", "finance")


async def settings_for(organisation_id) -> dict[str, Any]:
    row = await AssistantSettings.objects.filter(
        organisation_id=organisation_id
    ).afirst()
    if row is None:
        return {
            "writes_enabled": True,
            "write_roles": default_write_roles(),
            "voice_enabled": True,
            "force_own_speech": False,
            "allow_sharing": True,
            "confirm_shared_with_plan": False,
        }

    return {
        "writes_enabled": row.writes_enabled,
        "write_roles": list(row.write_roles),
        "voice_enabled": row.voice_enabled,
        "force_own_speech": row.force_own_speech,
        "allow_sharing": row.allow_sharing,
        "confirm_shared_with_plan": row.confirm_shared_with_plan,
    }


async def writes_allowed(principal: SecurityContext) -> bool:
    settings = await settings_for(principal.organisation_id)
    return settings["writes_enabled"] and principal.role in settings["write_roles"]


class GetAssistantSettingsService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await settings_for(self.organisation_id)


# Who may change what Ask Kora may do (ASK-PLAN-52).
SETTINGS_ROLES = ("owner", "admin")


class UpdateAssistantSettingsService(BaseService):
    def __init__(
        self,
        *,
        principal: SecurityContext,
        writes_enabled=None,
        write_roles=None,
        voice_enabled=None,
        force_own_speech=None,
        allow_sharing=None,
        confirm_shared_with_plan=None,
    ):
        self.principal = principal
        self.organisation_id = principal.organisation_id
        self.writes_enabled = writes_enabled
        self.write_roles = write_roles
        self.voice_enabled = voice_enabled
        self.force_own_speech = force_own_speech
        self.allow_sharing = allow_sharing
        self.confirm_shared_with_plan = confirm_shared_with_plan

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Save the settings that were sent and leave the others as they are."""

        if self.principal.role not in SETTINGS_ROLES:
            raise PermissionDeniedError("Only owners and admins can change this.")

        current = await settings_for(self.organisation_id)

        if self.writes_enabled is not None:
            current["writes_enabled"] = self.writes_enabled
        if self.write_roles is not None:
            current["write_roles"] = [r for r in ROLES if r in self.write_roles]
        if self.voice_enabled is not None:
            current["voice_enabled"] = self.voice_enabled
        if self.force_own_speech is not None:
            current["force_own_speech"] = self.force_own_speech
        if self.allow_sharing is not None:
            current["allow_sharing"] = self.allow_sharing
        if self.confirm_shared_with_plan is not None:
            current["confirm_shared_with_plan"] = self.confirm_shared_with_plan

        await AssistantSettings.objects.aupdate_or_create(
            organisation_id=self.organisation_id, defaults=current
        )
        return current
