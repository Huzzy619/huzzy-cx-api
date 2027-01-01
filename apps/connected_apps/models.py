"""AI apps people have connected to Kora, such as Claude or Cursor.

The app never signs in to Kora itself. Our MCP server does, as one fixed
client, and gives the app a token of its own (``apps/mcp_server``). These rows
are Kora's side of that: who approved it, for which workspace, and the codes
and refresh tokens our MCP server holds. Secrets are stored as hashes only.
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel


class ConnectedAppsSetting(BaseModel):
    """Whether a workspace lets AI apps in. No row means no."""

    organisation = models.OneToOneField(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="connected_apps_setting",
    )
    enabled = models.BooleanField(default=False)


class ConnectedApp(BaseModel):
    """One person's approval for one app to act for them in one workspace."""

    if TYPE_CHECKING:
        organisation_id: UUID
        membership_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="connected_apps",
    )
    membership = models.ForeignKey(
        "identity.OrganisationMembership",
        on_delete=models.CASCADE,
        related_name="connected_apps",
    )
    # What the app calls itself. Our MCP server tells us once sign-in finishes.
    name = models.CharField(max_length=120, blank=True)
    # Set when the code is exchanged; an approval nobody finished stays blank.
    connected_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "revoked_at"], name="connapp_org_revoked_idx"
            )
        ]

    def __str__(self) -> str:
        return f"{self.name or 'Unnamed app'} ({self.pk})"


class ConnectCode(BaseModel):
    """The one-time code that ends an approval."""

    if TYPE_CHECKING:
        app_id: UUID

    app = models.ForeignKey(
        ConnectedApp, on_delete=models.CASCADE, related_name="codes"
    )
    code_hash = models.CharField(max_length=64, unique=True)
    redirect_uri = models.CharField(max_length=500)
    code_challenge = models.CharField(max_length=128)
    expires_at = models.DateTimeField(db_index=True)
    used_at = models.DateTimeField(null=True, blank=True)


class ConnectRefreshToken(BaseModel):
    """Each works once. Used ones are kept a while, to notice a stolen copy."""

    if TYPE_CHECKING:
        app_id: UUID

    app = models.ForeignKey(
        ConnectedApp, on_delete=models.CASCADE, related_name="refresh_tokens"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
