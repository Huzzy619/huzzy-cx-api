"""Settings > Connected apps: the workspace switch, the list, Disconnect."""

from typing import Any

from django.conf import settings
from django.utils import timezone

from apps.audit.models import AuditEvent, arecord_audit_event
from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError, PermissionDeniedError
from apps.common.security import SecurityContext
from apps.connected_apps.repositories import (
    connected_app_repository,
    connected_apps_setting_repository,
)
from apps.organisations.models import Organisation

MANAGER_ROLES = ("owner", "admin")


class ListConnectedAppsService(BaseService):
    """Owners and admins see everyone's apps; others see their own."""

    def __init__(self, *, principal: SecurityContext):
        self.principal = principal

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        organisation_id = self.principal.organisation_id
        can_manage = self.principal.role in MANAGER_ROLES
        rows = connected_app_repository.connected(
            organisation_id, None if can_manage else self.principal.membership_id
        )

        return {
            "enabled": await connected_apps_setting_repository.aenabled(
                organisation_id
            ),
            "can_manage": can_manage,
            "server_url": f"{settings.MCP_PUBLIC_URL.rstrip('/')}/mcp",
            "apps": [
                {
                    "id": app.pk,
                    "name": app.name or "Unnamed app",
                    "person": app.membership.user.full_name
                    or app.membership.user.email,
                    "is_mine": str(app.membership_id) == self.principal.membership_id,
                    "connected_at": app.connected_at,
                    "last_used_at": app.last_used_at,
                }
                async for app in rows
            ],
        }


class SwitchConnectedAppsService(BaseService):
    def __init__(self, *, principal: SecurityContext, enabled: bool):
        self.principal = principal
        self.enabled = enabled

    async def process(self, *args: Any, **kwargs: Any) -> None:
        if self.principal.role not in MANAGER_ROLES:
            raise PermissionDeniedError("Only owners and admins can change this.")

        await connected_apps_setting_repository.aset_enabled(
            self.principal.organisation_id, self.enabled
        )
        await _audit(
            self.principal,
            "connected_apps.turned_on" if self.enabled else "connected_apps.turned_off",
        )


class DisconnectAppService(BaseService):
    """Your own app, or anyone's for owners and admins."""

    def __init__(self, *, principal: SecurityContext, app_id):
        self.principal = principal
        self.app_id = app_id

    async def process(self, *args: Any, **kwargs: Any) -> None:
        can_manage = self.principal.role in MANAGER_ROLES
        rows = connected_app_repository.connected(
            self.principal.organisation_id,
            None if can_manage else self.principal.membership_id,
        )
        if not await rows.filter(pk=self.app_id).aupdate(revoked_at=timezone.now()):
            raise NotFoundError("That app is not connected.")

        await _audit(self.principal, "connected_app.disconnected", str(self.app_id))


async def _audit(principal: SecurityContext, action: str, app_id: str = "") -> None:
    await arecord_audit_event(
        organisation=await Organisation.objects.aget(pk=principal.organisation_id),
        actor_type=AuditEvent.ActorType.USER,
        actor_id=principal.user_id or "",
        action=action,
        resource_type="ConnectedApp",
        resource_id=app_id,
    )
