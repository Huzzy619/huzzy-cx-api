"""Support case records created through approved integrations or the voicebot.

Case data stays minimal: the authoritative case may live in the customer's own
ticketing system, and this record holds the reference and status needed to
support the caller.
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager


class SupportCase(BaseModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        PENDING = "pending", "Pending"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"

    class CreatedVia(models.TextChoices):
        VOICE = "voice", "Voice agent"
        MANUAL = "manual", "Manual"
        INTEGRATION = "integration", "Integration"

    class Delivery(models.TextChoices):
        """Whether the ticket reached the business's own help desk."""

        KEPT = "kept", "Kept in Kora"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Not sent"
        # No clear answer came back, so a person has to look before it is resent.
        CHECK = "check", "Check the help desk"

    if TYPE_CHECKING:
        organisation_id: UUID
        customer_id: UUID | None
        interaction_id: UUID | None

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
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="support_cases",
    )
    ticket_type = models.ForeignKey(
        "tickets.TicketType",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="support_cases",
    )
    description = models.TextField(blank=True)
    # [{"question": "...", "answer": "..."}]
    answers = models.JSONField(default=list, blank=True)
    # {"name": "", "phone": "", "email": ""}
    contact = models.JSONField(default=dict, blank=True)
    raised_by = models.ForeignKey(
        "identity.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    delivery_status = models.CharField(
        max_length=16, choices=Delivery.choices, default=Delivery.KEPT
    )
    delivery_error = models.CharField(max_length=255, blank=True)
    # Which kind of help desk it went to ("freshdesk").
    provider = models.CharField(max_length=20, blank=True)
    # Which account there, since a ticket number means nothing in another one.
    provider_account = models.CharField(max_length=255, blank=True)
    external_url = models.URLField(max_length=512, blank=True)
    # The help desk's own word for the status. Blank until it is known.
    external_status = models.CharField(max_length=100, blank=True)
    external_updated_at = models.DateTimeField(null=True, blank=True)
    status_checked_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    # One sender at a time: set while a worker is sending.
    claimed_until = models.DateTimeField(null=True, blank=True)
    # An earlier attempt may have got through, so look before sending again.
    maybe_sent = models.BooleanField(default=False)

    class Meta(BaseModel.Meta):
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
            models.Index(
                fields=["delivery_status", "next_attempt_at"],
                name="support_case_delivery_idx",
            ),
            models.Index(
                fields=["organisation", "external_reference"],
                name="support_case_external_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.reference


class VaultSecret(BaseModel):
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


class IntegrationSource(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        tools: RelatedManager[ToolDefinition]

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

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="uniq_source_name_per_org",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class ToolDefinition(BaseModel):
    if TYPE_CHECKING:
        source_id: UUID

        def get_action_tier_display(self) -> str: ...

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
    # What people read. The AI reads ``name`` and ``description``; rediscovery
    # refreshes those and leaves these alone.
    display_name = models.CharField(max_length=80, blank=True)
    summary = models.CharField(max_length=200, blank=True)
    input_schema = models.JSONField(default=dict, blank=True)
    output_schema = models.JSONField(default=dict, blank=True)
    http_method = models.CharField(max_length=16, blank=True)
    http_path = models.CharField(max_length=512, blank=True)
    mcp_tool_name = models.CharField(max_length=128, blank=True)
    requires_idv = models.BooleanField(default=False)
    action_tier = models.CharField(
        max_length=16, choices=ActionTier.choices, default=ActionTier.READ
    )
    # Set when someone chose action_tier / requires_idv by hand; rediscovery
    # then keeps their choice instead of re-guessing from the spec.
    classification_locked = models.BooleanField(default=False)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PROPOSED
    )
    proposed_by = models.CharField(
        max_length=16, choices=ProposedBy.choices, default=ProposedBy.ASSISTANT
    )
    speech_hint = models.CharField(max_length=240, blank=True)
    hra_code = models.CharField(
        max_length=80,
        blank=True,
        help_text="HighRiskActionDefinition.code when action_tier is high_risk.",
    )

    class Meta(BaseModel.Meta):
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


class KnowledgeSource(BaseModel):
    if TYPE_CHECKING:
        document_count: int
        indexed_count: int
        documents: RelatedManager[KnowledgeDocument]
        organisation_id: UUID

    """Named catalog of approved documents an agent may search."""

    class Status(models.TextChoices):
        READY = "ready", "Ready"
        EMPTY = "empty", "Empty"
        ERROR = "error", "Error"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="knowledge_sources",
    )
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.EMPTY
    )
    last_error_class = models.CharField(max_length=80, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="uniq_knowledge_source_name_per_org",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class KnowledgeDocument(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        source_id: UUID

    """
    Approved document (paste or Docling-extracted) 
    indexed into Milvus when configured.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        INDEXED = "indexed", "Indexed"
        FAILED = "failed", "Failed"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="knowledge_documents",
    )
    source = models.ForeignKey(
        KnowledgeSource,
        on_delete=models.CASCADE,
        related_name="documents",
    )
    title = models.CharField(max_length=255)
    content = models.TextField()
    content_hash = models.CharField(max_length=64, blank=True)
    chunk_count = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING
    )
    last_error_class = models.CharField(max_length=80, blank=True)
    original_filename = models.CharField(max_length=255, blank=True)
    content_type = models.CharField(max_length=128, blank=True)
    size_bytes = models.PositiveIntegerField(default=0)
    object_key = models.CharField(max_length=512, blank=True)
    source_url = models.URLField(max_length=2048, blank=True)
    # The docling-serve task converting this document, while it is pending.
    conversion_task_id = models.CharField(max_length=64, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "source", "-created_at"],
                name="knowledge_doc_org_source_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.title


class ToolInvocation(BaseModel):
    if TYPE_CHECKING:
        tool_id: UUID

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

    class Meta(BaseModel.Meta):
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
