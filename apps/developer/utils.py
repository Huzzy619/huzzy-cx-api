"""Small helpers for developer HTTP views."""

from apps.billing.services.entitlements import require_plan_entitlement
from apps.common.exceptions import PermissionDeniedError
from apps.common.permissions import Permission
from apps.common.security import SecurityContext


async def require_key_manager(auth: SecurityContext) -> None:
    if auth.role == "api_consumer":
        raise PermissionDeniedError("API keys cannot manage API keys.")
    auth.require(Permission.DEVELOPER_KEYS_MANAGE)
    await require_plan_entitlement(
        organisation_id=auth.organisation_id,
        entitlement="developer_api",
    )
