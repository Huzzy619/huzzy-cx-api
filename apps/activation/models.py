"""Activation: the welcome answers, template provenance and sample mode (S33)."""

from django.db import models

from apps.common.models import BaseModel


class OnboardingProfile(BaseModel):
    """One row per organisation, in a new table so the Organisation row is untouched."""

    class Goal(models.TextChoices):
        INBOUND_CALLS = "inbound_calls", "Answer inbound calls"
        WHATSAPP = "whatsapp", "Answer WhatsApp"
        OUTBOUND = "outbound", "Run outbound campaigns"
        EXPLORE = "explore", "Just explore"

    class Industry(models.TextChoices):
        FINTECH = "fintech", "Fintech"
        LOGISTICS = "logistics", "Logistics"
        HEALTHCARE = "healthcare", "Healthcare"
        RETAIL = "retail", "Retail"
        OTHER = "other", "Other"

    organisation = models.OneToOneField(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="onboarding_profile",
    )
    goal = models.CharField(max_length=20, choices=Goal.choices, blank=True)
    industry = models.CharField(max_length=20, choices=Industry.choices, blank=True)
    # Answered or skipped: the welcome step shows once (ACT-01).
    welcomed_at = models.DateTimeField(null=True, blank=True)
    welcome_skipped = models.BooleanField(default=False)
    # "I'll finish later" (FLEET-42), shared across the owner's devices.
    checklist_dismissed_at = models.DateTimeField(null=True, blank=True)
    # Sample mode (ACT-30–32).
    sample_mode = models.BooleanField(default=False)
    sample_enabled_at = models.DateTimeField(null=True, blank=True)
    # Set when the first real conversation switched sample mode off (ACT-32).
    sample_auto_off_at = models.DateTimeField(null=True, blank=True)
    # Activation funnel (S33 §6): sign-up is the organisation's created_at.
    first_test_at = models.DateTimeField(null=True, blank=True)
    first_real_conversation_at = models.DateTimeField(null=True, blank=True)


class AgentTemplateBinding(BaseModel):
    """The template an agent came from, and its mock-data tools (ACT-12)."""

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="agent_template_bindings",
    )
    voice_agent = models.OneToOneField(
        "voice_agents.VoiceAgent",
        on_delete=models.CASCADE,
        related_name="template_binding",
    )
    template_key = models.CharField(max_length=40)
    # Integration tool names bound to a mock source (the Mockoon mock bank).
    mock_tools = models.JSONField(default=list, blank=True)
    # Owner confirmed the mock tools may go live as they are.
    mock_confirmed_at = models.DateTimeField(null=True, blank=True)
    mock_confirmed_by_id = models.UUIDField(null=True, blank=True)
    # The starter suite this agent got (STUDIO-30 hook for S31 test suites).
    starter_suite_id = models.UUIDField(null=True, blank=True)

    @property
    def blocks_live_channel(self) -> bool:
        return bool(self.mock_tools) and self.mock_confirmed_at is None
