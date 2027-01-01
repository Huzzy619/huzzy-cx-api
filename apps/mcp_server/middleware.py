"""What happens around every request an AI app makes."""

import logging
from typing import Any

from django.conf import settings
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware, MiddlewareContext

from apps.audit.models import AuditEvent, arecord_audit_event
from apps.common.exceptions import RateLimitedError
from apps.identity.services.sign_in import throttle
from apps.mcp_server.auth import principal_of
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)


class KoraMiddleware(Middleware):
    """Counts each person's calls, and records them in the audit log."""

    async def on_call_tool(self, context: MiddlewareContext[Any], call_next: Any):
        token = get_access_token()
        if token is None:
            raise ToolError("Sign in to Kora first.")

        person = principal_of(token)

        try:
            await throttle.hit(
                f"mcp:{person.user_id}", limit=settings.MCP_RATE_LIMIT, window=60
            )
        except RateLimitedError:
            raise ToolError("Too many requests. Wait a minute and try again.") from None

        worked = False

        try:
            result = await call_next(context)
            worked = True
            return result
        finally:
            await self._record(token, person, context.message.name, worked)

    async def _record(self, token, person, tool: str, worked: bool) -> None:
        """Which tool and whether it worked; never what was asked or answered."""

        try:
            await arecord_audit_event(
                organisation=Organisation(pk=person.organisation_id),
                actor_type=AuditEvent.ActorType.USER,
                actor_id=person.user_id or "",
                action="connected_app.tool_used",
                resource_type="ConnectedApp",
                resource_id=token.claims["app_id"],
                metadata={
                    "app": token.claims["app_name"],
                    "tool": tool[:100],
                    "worked": worked,
                },
            )
        except Exception:
            logger.exception("connected app audit failed")
