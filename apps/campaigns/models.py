"""Outbound calls: campaigns, callbacks and dial attempts.

This app owns every record involved in placing an outbound voice call: campaign
configuration, staged audiences and contacts, low-level dial attempts, customer
contact preferences / suppression, callback requests and denormalised metrics.

Provider outcomes are never guessed. A ``DialAttempt`` only reaches
``connected``, ``failed``, ``abandoned`` or ``completed`` through a provider
event; an ambiguous outcome is stored as ``unknown`` and reconciled later
before the number is dialled again (see ``apps.campaigns.state``).
"""

from datetime import time
from typing import TYPE_CHECKING
from uuid import UUID

from django.conf import settings
from django.db import models

from apps.common.models import BaseModel

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager


class ContactPreference(BaseModel):
    """A customer's standing consent to receive calls.

    ``allow_calls=False`` is a durable opt-out. Suppression entries capture
    blocking reasons that do not come from the customer directly (legal
    no-call registries, disputes, clawbacks).
    """

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="campaign_contact_preferences",
    )
    customer = models.ForeignKey(
        "customers.Customer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="campaign_contact_preferences",
    )
    phone_number = models.CharField(max_length=32)
    allow_calls = models.BooleanField(default=True)
    opt_out_reason = models.CharField(max_length=120, blank=True)
    opt_out_source = models.CharField(max_length=40, blank=True)
    opt_out_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "phone_number"],
                name="uniq_contact_pref_org_phone",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "allow_calls"],
                name="contact_pref_org_allow_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"pref:{self.phone_number}:{'allow' if self.allow_calls else 'optout'}"


class SuppressionEntry(BaseModel):
    """A number-level block that is not driven by the customer's own choice."""

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="campaign_suppression_entries",
    )
    customer = models.ForeignKey(
        "customers.Customer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="campaign_suppression_entries",
    )
    phone_number = models.CharField(max_length=32)
    reason = models.CharField(max_length=120, blank=True)
    source = models.CharField(max_length=40, blank=True)
    is_active = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "phone_number"],
                name="uniq_suppression_org_phone",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "is_active"],
                name="suppression_org_active_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"suppress:{self.phone_number}"


class OutboundCampaign(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        contact_centre_id: UUID
        voice_agent_id: UUID | None
        voice_agent_version_id: UUID | None
        workflow_definition_id: UUID | None
        approved_by_id: UUID | None
        contacts: RelatedManager[CampaignContact]
        audiences: RelatedManager[CampaignAudience]

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        APPROVED = "approved", "Approved"
        SCHEDULED = "scheduled", "Scheduled"
        RUNNING = "running", "Running"
        PAUSED = "paused", "Paused"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    class Purpose(models.TextChoices):
        SERVICE = "service", "Service"
        OPERATIONAL = "operational", "Operational"
        COLLECTIONS = "collections", "Collections"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="outbound_campaigns",
    )
    contact_centre = models.ForeignKey(
        "contact_centres.ContactCentre",
        on_delete=models.PROTECT,
        related_name="outbound_campaigns",
    )
    channel_connection = models.ForeignKey(
        "contact_centres.ChannelConnection",
        on_delete=models.PROTECT,
        related_name="outbound_campaigns",
    )
    voice_agent = models.ForeignKey(
        "voice_agents.VoiceAgent",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="outbound_campaigns",
    )
    voice_agent_version = models.ForeignKey(
        "voice_agents.VoiceAgentVersion",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="outbound_campaigns",
    )
    # Optional orchestration. Unset → agent-direct dial (simple path forever).
    workflow_definition = models.ForeignKey(
        "workflows.WorkflowDefinition",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="outbound_campaigns",
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    purpose = models.CharField(
        max_length=24, choices=Purpose.choices, blank=True, default=""
    )

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT
    )

    scheduled_start = models.DateTimeField(null=True, blank=True)
    scheduled_end = models.DateTimeField(null=True, blank=True)
    contact_hours_start = models.TimeField(default=time(9, 0))
    contact_hours_end = models.TimeField(default=time(17, 0))
    max_calls_per_minute = models.PositiveIntegerField(default=60)
    max_concurrent_calls = models.PositiveIntegerField(default=25)
    attempt_cap = models.PositiveSmallIntegerField(default=3)
    retry_after_seconds = models.PositiveIntegerField(default=300)
    estimated_minutes_per_attempt = models.PositiveSmallIntegerField(default=3)

    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="kora_approved_campaigns",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    run_started_at = models.DateTimeField(null=True, blank=True)
    run_finished_at = models.DateTimeField(null=True, blank=True)
    pause_reason = models.CharField(max_length=120, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(scheduled_start__isnull=True)
                    | models.Q(scheduled_end__isnull=True)
                    | models.Q(scheduled_end__gte=models.F("scheduled_start"))
                ),
                name="campaign_window_ordered",
            ),
            models.CheckConstraint(
                condition=models.Q(max_calls_per_minute__gt=0),
                name="campaign_rate_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(max_concurrent_calls__gt=0),
                name="campaign_concurrency_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(attempt_cap__gt=0),
                name="campaign_attempt_cap_positive",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "status"],
                name="campaign_org_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def is_running(self) -> bool:
        return self.status == self.Status.RUNNING


class CampaignAudience(BaseModel):
    """One staged batch of contacts for a campaign.

    ``staging`` while contacts are being imported; ``ready`` once the load is
    complete and the campaign may be approved against it.
    """

    class Status(models.TextChoices):
        STAGING = "staging", "Staging"
        READY = "ready", "Ready"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="campaign_audiences",
    )
    campaign = models.ForeignKey(
        OutboundCampaign,
        on_delete=models.CASCADE,
        related_name="audiences",
    )
    name = models.CharField(max_length=120)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.STAGING
    )
    source_reference = models.CharField(max_length=200, blank=True)
    consent_attested = models.BooleanField(default=False)
    consent_attested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="kora_campaign_audience_attestations",
    )
    consent_attested_at = models.DateTimeField(null=True, blank=True)
    total_contacts = models.PositiveIntegerField(default=0)
    invalid_contacts = models.PositiveIntegerField(default=0)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["campaign", "status"],
                name="campaign_audience_stage_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class CampaignContact(BaseModel):
    if TYPE_CHECKING:
        campaign_id: UUID
        organisation_id: UUID
        audience_id: UUID | None

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        DIALING = "dialing", "Dialing"
        FINISHED = "finished", "Finished"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="campaign_contacts",
    )
    campaign = models.ForeignKey(
        OutboundCampaign,
        on_delete=models.CASCADE,
        related_name="contacts",
    )
    audience = models.ForeignKey(
        CampaignAudience,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contacts",
    )
    customer = models.ForeignKey(
        "customers.Customer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="campaign_contacts",
    )
    phone_number = models.CharField(max_length=32)
    priority = models.PositiveSmallIntegerField(default=100)
    consent_ref = models.CharField(max_length=255, blank=True)
    consent_at = models.DateTimeField(null=True, blank=True)
    consent_purpose = models.CharField(max_length=24, blank=True)
    time_zone = models.CharField(max_length=64, blank=True)
    # S32: name and custom columns mapped at import. Nullable for older code.
    attributes = models.JSONField(null=True, blank=True)

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    attempt_count = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    next_available_at = models.DateTimeField(null=True, blank=True)
    finished_reason = models.CharField(max_length=80, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["campaign", "phone_number"],
                name="uniq_campaign_contact_phone",
            ),
        ]
        indexes = [
            models.Index(
                fields=["campaign", "status", "next_available_at"],
                name="campaign_contact_due_idx",
            ),
            models.Index(
                fields=["organisation", "status"],
                name="cc_contact_org_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.campaign_id}:{self.phone_number}:{self.status}"


class CallbackRequest(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

    """A customer-initiated promise to call a number back.

    Callbacks are the first outbound use case and share the dialling engine.
    Because a callback is initiated by the customer, consent is implied; the
    number is still suppressed if a later opt-out arrives.
    """

    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        SCHEDULED = "scheduled", "Scheduled"
        DIALING = "dialing", "Dialing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="callback_requests",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="callback_requests",
    )
    contact_centre = models.ForeignKey(
        "contact_centres.ContactCentre",
        on_delete=models.PROTECT,
        related_name="callback_requests",
    )
    channel_connection = models.ForeignKey(
        "contact_centres.ChannelConnection",
        on_delete=models.PROTECT,
        related_name="callback_requests",
    )
    queue = models.ForeignKey(
        "contact_centres.Queue",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="callback_requests",
    )
    voice_agent = models.ForeignKey(
        "voice_agents.VoiceAgent",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="callback_requests",
    )
    phone_number = models.CharField(max_length=32)
    callback_reason = models.CharField(max_length=200, blank=True)
    # Details about the person, for the agent's {{placeholders}} on this call.
    variables = models.JSONField(default=dict, blank=True)

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.REQUESTED
    )
    preferred_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="kora_callback_requests",
    )

    attempt_count = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=120, blank=True)
    fail_reason = models.CharField(max_length=120, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "status", "preferred_at"],
                name="callback_org_status_due_idx",
            ),
            models.Index(
                fields=["phone_number"],
                name="callback_phone_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"callback:{self.phone_number}:{self.status}"

    @property
    def is_open(self) -> bool:
        return self.status in {
            self.Status.REQUESTED,
            self.Status.SCHEDULED,
            self.Status.DIALING,
        }


class DialAttempt(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        interaction_id: UUID | None
        campaign_id: UUID | None
        campaign_contact_id: UUID | None
        callback_request_id: UUID | None

    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        DIALING = "dialing", "Dialing"
        CONNECTED = "connected", "Connected"
        FAILED = "failed", "Failed"
        ABANDONED = "abandoned", "Abandoned"
        COMPLETED = "completed", "Completed"
        UNKNOWN = "unknown", "Unknown"
        CANCELLED = "cancelled", "Cancelled"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="dial_attempts",
    )
    campaign = models.ForeignKey(
        OutboundCampaign,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dial_attempts",
    )
    campaign_contact = models.ForeignKey(
        CampaignContact,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dial_attempts",
    )
    callback_request = models.ForeignKey(
        CallbackRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dial_attempts",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dial_attempts",
    )
    # The provider's call identity. Empty only for a dial whose outcome is
    # ambiguous and carries no call id.
    provider_call_id = models.CharField(max_length=255, blank=True)

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.REQUESTED
    )
    attempt_number = models.PositiveSmallIntegerField(default=1)
    error_code = models.CharField(max_length=80, blank=True)
    error_message = models.CharField(max_length=500, blank=True)
    connected_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    reconciled_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "status", "created_at"],
                name="dial_attempt_org_status_idx",
            ),
            models.Index(
                fields=["campaign", "status"],
                name="dial_attempt_campaign_idx",
            ),
            models.Index(
                fields=["campaign_contact", "status"],
                name="dial_attempt_contact_idx",
            ),
            models.Index(
                fields=["interaction"],
                name="dial_attempt_interaction_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"dial:{self.provider_call_id}:{self.status}"

    @property
    def is_open(self) -> bool:
        return self.status in {
            self.Status.REQUESTED,
            self.Status.DIALING,
            self.Status.CONNECTED,
            self.Status.UNKNOWN,
        }

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            self.Status.COMPLETED,
            self.Status.FAILED,
            self.Status.ABANDONED,
            self.Status.CANCELLED,
        }


class CampaignMetric(BaseModel):
    if TYPE_CHECKING:
        campaign_id: UUID

    """Denormalised counters for one campaign over one period.

    ``connected`` counts attempts that were answered (status ``connected`` or
    ``completed``); it is distinct from ``completed`` (answered *and* ended).
    """

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="campaign_metrics",
    )
    campaign = models.ForeignKey(
        OutboundCampaign,
        on_delete=models.CASCADE,
        related_name="metrics",
    )
    period_start = models.DateField()
    period_end = models.DateField(null=True, blank=True)

    dialed_count = models.PositiveIntegerField(default=0)
    connected_count = models.PositiveIntegerField(default=0)
    abandoned_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    completed_count = models.PositiveIntegerField(default=0)
    unknown_count = models.PositiveIntegerField(default=0)
    opted_out_count = models.PositiveIntegerField(default=0)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["campaign", "period_start"],
                name="uniq_campaign_metric_period",
            ),
        ]
        indexes = [
            models.Index(
                fields=["campaign", "period_start"],
                name="campaign_metric_campaign_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"metric:{self.campaign_id}:{self.period_start}"


class AudienceImport(BaseModel):
    """A CSV staged for a campaign audience (S32): mapping, validation report,
    the valid rows awaiting commit, and a downloadable error file. The source
    text and rows are purged after ``expires_at`` (7 days)."""

    if TYPE_CHECKING:
        organisation_id: UUID
        campaign_id: UUID
        audience_id: UUID | None

    class Status(models.TextChoices):
        VALIDATED = "validated", "Validated"
        IMPORTED = "imported", "Imported"
        EXPIRED = "expired", "Expired"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="campaign_audience_imports",
    )
    campaign = models.ForeignKey(
        OutboundCampaign,
        on_delete=models.CASCADE,
        related_name="audience_imports",
    )
    audience = models.ForeignKey(
        CampaignAudience,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="imports",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="campaign_audience_imports",
    )
    file_name = models.CharField(max_length=255, blank=True)
    mapping = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.VALIDATED
    )
    total_rows = models.PositiveIntegerField(default=0)
    valid_rows = models.PositiveIntegerField(default=0)
    invalid_rows = models.PositiveIntegerField(default=0)
    duplicate_rows = models.PositiveIntegerField(default=0)
    missing_consent_rows = models.PositiveIntegerField(default=0)
    suppressed_rows = models.PositiveIntegerField(default=0)
    report = models.JSONField(default=dict, blank=True)
    staged_contacts = models.JSONField(default=list, blank=True)
    error_csv = models.TextField(blank=True)
    duration_ms = models.PositiveIntegerField(default=0)
    imported_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "campaign", "-created_at"],
                name="aud_import_org_campaign_idx",
            ),
        ]
