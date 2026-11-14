"""Support case records created through approved integrations or the voicebot.

Case data stays minimal: the authoritative case may live in the customer's own
ticketing system, and this record holds the reference and status needed to
support the caller.
"""

from __future__ import annotations

from django.db import models

from apps.common.models import TimestampedModel, UUIDModel


class SupportCase(UUIDModel, TimestampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        PENDING = "pending", "Pending"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"

    class CreatedVia(models.TextChoices):
        VOICE = "voice", "Voice agent"
        MANUAL = "manual", "Manual"
        INTEGRATION = "integration", "Integration"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="support_cases",
    )
    customer = models.ForeignKey(
        "customers.Customer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="support_cases",
    )
    reference = models.CharField(max_length=64)
    subject = models.CharField(max_length=255)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.OPEN
    )
    external_reference = models.CharField(max_length=255, blank=True)
    created_via = models.CharField(
        max_length=20, choices=CreatedVia.choices, default=CreatedVia.VOICE
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "reference"],
                name="uniq_support_case_reference_per_org",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "status"],
                name="support_case_org_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.reference


class VaultSecret(UUIDModel, TimestampedModel):
    """Ciphertext for one tenant credential. The API never returns this row."""

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="vault_secrets",
    )
    ref = models.CharField(max_length=255, unique=True)
    ciphertext = models.TextField()

    def __str__(self) -> str:
        return self.ref


class IntegrationSource(UUIDModel, TimestampedModel):
    class SourceType(models.TextChoices):
        OPENAPI = "openapi", "OpenAPI"
        MCP = "mcp", "MCP"

    class AuthType(models.TextChoices):
        NONE = "none", "None"
        API_KEY = "api_key", "API key"
        BEARER = "bearer", "Bearer"
        OAUTH2_CLIENT_CREDENTIALS = (
            "oauth2_client_credentials",
            "OAuth2 client credentials",
        )

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        CONNECTED = "connected", "Connected"
        ERROR = "error", "Error"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="integration_sources",
    )
    name = models.CharField(max_length=120)
    source_type = models.CharField(max_length=16, choices=SourceType.choices)
    base_url = models.URLField(max_length=512, blank=True)
    mcp_server_url = models.URLField(max_length=512, blank=True)
    spec = models.JSONField(default=dict, blank=True)
    spec_url = models.URLField(max_length=512, blank=True)
    auth_type = models.CharField(
        max_length=32, choices=AuthType.choices, default=AuthType.NONE
    )
    vault_secret_ref = models.CharField(max_length=255, blank=True)
    timeout_seconds = models.FloatField(default=1.8)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.DRAFT
    )
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_error_class = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="uniq_source_name_per_org",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class ToolDefinition(UUIDModel, TimestampedModel):
    class ActionTier(models.TextChoices):
        READ = "read", "Read"
        WRITE = "write", "Write"
        HIGH_RISK = "high_risk", "High risk"

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        ENABLED = "enabled", "Enabled"
        DISABLED = "disabled", "Disabled"

    class ProposedBy(models.TextChoices):
        ASSISTANT = "assistant", "Assistant"
        HUMAN = "human", "Human"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="tool_definitions",
    )
    source = models.ForeignKey(
        IntegrationSource,
        on_delete=models.CASCADE,
        related_name="tools",
    )
    name = models.CharField(max_length=128)
    description = models.TextField(blank=True)
    input_schema = models.JSONField(default=dict, blank=True)
    output_schema = models.JSONField(default=dict, blank=True)
    http_method = models.CharField(max_length=16, blank=True)
    http_path = models.CharField(max_length=512, blank=True)
    mcp_tool_name = models.CharField(max_length=128, blank=True)
    requires_idv = models.BooleanField(default=False)
    action_tier = models.CharField(
        max_length=16, choices=ActionTier.choices, default=ActionTier.READ
    )
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PROPOSED
    )
    proposed_by = models.CharField(
        max_length=16, choices=ProposedBy.choices, default=ProposedBy.ASSISTANT
    )
    speech_hint = models.CharField(max_length=240, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="uniq_tool_name_per_org",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "status"],
                name="tool_org_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class ToolInvocation(UUIDModel, TimestampedModel):
    class Status(models.TextChoices):
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        TIMEOUT = "timeout", "Timeout"
        BLOCKED_SECURITY = "blocked_security", "Blocked"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="tool_invocations",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.PROTECT,
        related_name="tool_invocations",
    )
    tool = models.ForeignKey(
        ToolDefinition,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invocations",
    )
    tool_name = models.CharField(max_length=128)
    args_hash = models.CharField(max_length=64, blank=True)
    result_summary = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices)
    latency_ms = models.FloatField(default=0)
    idempotency_key = models.CharField(max_length=128)
    error_code = models.CharField(max_length=64, blank=True)
    http_status_code = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "idempotency_key"],
                name="uniq_tool_idempotency",
            ),
        ]
        indexes = [
            models.Index(
                fields=["interaction", "created_at"],
                name="tool_inv_interaction_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.tool_name}:{self.status}"
