"""The /connect page: check the request, then approve it.

Both act on the workspace the person is signed in to. To connect another one
they switch to it first, which runs that workspace's own sign-in checks.
"""

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from django.conf import settings

from apps.audit.models import AuditEvent, arecord_audit_event
from apps.common.base_service import BaseService
from apps.common.exceptions import PermissionDeniedError, ValidationError
from apps.common.security import SecurityContext
from apps.connected_apps.repositories import (
    connected_app_repository,
    connected_apps_setting_repository,
)
from apps.connected_apps.services import tokens
from apps.mcp_server.catalogue import what_apps_can_do
from apps.organisations.models import Organisation

CLIENT_ID = "kora-mcp"


def callback_url() -> str:
    """The only address a sign-in may return to: our own MCP server."""

    return f"{settings.MCP_PUBLIC_URL.rstrip('/')}/auth/callback"


@dataclass(frozen=True)
class SignInRequest:
    response_type: str
    client_id: str
    redirect_uri: str
    state: str
    code_challenge: str
    code_challenge_method: str

    def check(self) -> None:
        if (
            self.response_type != "code"
            or self.client_id != CLIENT_ID
            or self.redirect_uri != callback_url()
            or not self.state
            or not self.code_challenge
            or self.code_challenge_method != "S256"
        ):
            raise ValidationError(
                "This sign-in link isn't valid. Start again from your AI app."
            )

    def answer(self, **params: str) -> str:
        query = urlencode({**params, "state": self.state})
        return f"{callback_url()}?{query}"


class CheckSignInService(BaseService):
    def __init__(self, *, principal: SecurityContext, request: SignInRequest):
        self.principal = principal
        self.request = request

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.request.check()
        enabled = await connected_apps_setting_repository.aenabled(
            self.principal.organisation_id
        )
        return {
            "enabled": enabled,
            "cancel_url": self.request.answer(
                error="access_denied", error_description="You chose not to connect."
            ),
            **await what_apps_can_do(self.principal),
        }


class ApproveSignInService(BaseService):
    def __init__(self, *, principal: SecurityContext, request: SignInRequest):
        self.principal = principal
        self.request = request

    async def process(self, *args: Any, **kwargs: Any) -> str:
        """Where to send the browser, with a one-time code."""

        self.request.check()
        organisation_id = self.principal.organisation_id
        if not await connected_apps_setting_repository.aenabled(organisation_id):
            raise PermissionDeniedError(
                "AI apps are turned off for this workspace. An owner or admin can "
                "turn them on in Settings > Connected apps."
            )

        app = await connected_app_repository.acreate(
            organisation_id=organisation_id,
            membership_id=self.principal.membership_id,
        )
        code = await tokens.create_code(
            app,
            redirect_uri=self.request.redirect_uri,
            code_challenge=self.request.code_challenge,
        )

        await arecord_audit_event(
            organisation=await Organisation.objects.aget(pk=organisation_id),
            actor_type=AuditEvent.ActorType.USER,
            actor_id=self.principal.user_id or "",
            action="connected_app.approved",
            resource_type="ConnectedApp",
            resource_id=str(app.pk),
        )

        return self.request.answer(code=code)
