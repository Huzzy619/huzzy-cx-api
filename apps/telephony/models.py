"""SIP trunks, DIDs, and WhatsApp voice connections."""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager


class SipTrunk(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        dids: RelatedManager[InboundDid]

    """A long-lived LiveKit inbound trunk for one organisation.

    LiveKit caches trunks. Create one and reuse it; do not create a trunk per
    call.
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        DISABLED = "disabled", "Disabled"
        PENDING = "pending", "Pending"
        ERROR = "error", "Error"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="sip_trunks",
    )
    contact_centre = models.ForeignKey(
        "contact_centres.ContactCentre",
        on_delete=models.PROTECT,
        related_name="sip_trunks",
    )
    provider = models.CharField(max_length=80, default="livekit")
    name = models.CharField(max_length=120)
    livekit_trunk_id = models.CharField(max_length=128, blank=True)
    livekit_outbound_trunk_id = models.CharField(max_length=128, blank=True)
    livekit_dispatch_rule_id = models.CharField(max_length=128, blank=True)
    allowed_addresses = models.JSONField(default=list, blank=True)
    auth_username = models.CharField(max_length=128, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE
    )
    # Twilio Elastic SIP link (provider=twilio).
    twilio_account_sid = models.CharField(max_length=64, blank=True)
    twilio_trunk_sid = models.CharField(max_length=64, blank=True)
    twilio_termination_uri = models.CharField(max_length=255, blank=True)
    auth_token_vault_ref = models.CharField(max_length=255, blank=True)
    connection_status = models.CharField(max_length=32, blank=True, default="")
    last_error = models.TextField(blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="uniq_sip_trunk_name",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.provider}:{self.name}"


class InboundDid(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        trunk_id: UUID
        voice_agent_version_id: UUID | None
        workflow_definition_id: UUID | None

    """One E.164 number. A number belongs to exactly one organisation."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        DISABLED = "disabled", "Disabled"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="inbound_dids",
    )
    trunk = models.ForeignKey(
        SipTrunk,
        on_delete=models.PROTECT,
        related_name="dids",
    )
    e164 = models.CharField(max_length=32, unique=True)
    voice_agent_version = models.ForeignKey(
        "voice_agents.VoiceAgentVersion",
        on_delete=models.PROTECT,
        related_name="inbound_dids",
        null=True,
        blank=True,
    )
    # Optional orchestration. When set and published, inbound prefers the
    # workflow over voice_agent_version (simple path still supported).
    workflow_definition = models.ForeignKey(
        "workflows.WorkflowDefinition",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inbound_dids",
    )
    channel_connection = models.ForeignKey(
        "contact_centres.ChannelConnection",
        on_delete=models.PROTECT,
        related_name="inbound_dids",
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE
    )

    def __str__(self) -> str:
        return self.e164


class WhatsAppVoiceConnection(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        channel_connection_id: UUID

    """LiveKit Cloud WhatsApp Connector link for one WABA phone number."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACTIVE = "active", "Active"
        DISABLED = "disabled", "Disabled"
        ERROR = "error", "Error"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="whatsapp_voice_connections",
    )
    contact_centre = models.ForeignKey(
        "contact_centres.ContactCentre",
        on_delete=models.PROTECT,
        related_name="whatsapp_voice_connections",
    )
    name = models.CharField(max_length=120)
    whatsapp_phone_number_id = models.CharField(max_length=64)
    display_e164 = models.CharField(max_length=32, blank=True)
    cloud_api_version = models.CharField(max_length=16, default="26.0")
    access_token_vault_ref = models.CharField(max_length=255, blank=True)
    webhook_verify_token = models.CharField(max_length=128, blank=True)
    voice_agent_name = models.CharField(max_length=128, blank=True)
    channel_connection = models.ForeignKey(
        "contact_centres.ChannelConnection",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="whatsapp_voice_connections",
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    last_error = models.TextField(blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "whatsapp_phone_number_id"],
                name="uniq_wa_voice_phone_number_id",
            ),
        ]

    def __str__(self) -> str:
        return f"wa:{self.whatsapp_phone_number_id}"
