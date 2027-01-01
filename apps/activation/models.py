"""Activation: the welcome answers, template provenance and sample mode (S33)."""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models
from django.utils import timezone

from apps.common.models import BaseModel

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager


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

    if TYPE_CHECKING:
        organisation_id: UUID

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


class AgentTemplate(BaseModel):
    """A starting point in the template gallery, shared by every organisation.

    Agents copy a template when they are made, so changing or removing one
    never touches an agent.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"

    if TYPE_CHECKING:
        tests: RelatedManager[AgentTemplateTest]

    # Stays the same for good: agents remember the template they came from.
    key = models.SlugField(max_length=40, unique=True, editable=False)
    name = models.CharField(max_length=80)
    category = models.CharField(
        max_length=60, help_text="The heading it sits under in the gallery."
    )
    industry = models.CharField(
        max_length=20,
        choices=OnboardingProfile.Industry.choices,
        blank=True,
        help_text="Recommend it to new organisations in this industry.",
    )
    summary = models.CharField(
        max_length=200, help_text="One line shown under the name."
    )
    greeting = models.CharField(max_length=600)
    system_prompt = models.TextField("instructions", max_length=8000)
    tools = models.JSONField("abilities", default=list)
    # Integration tools bound to a mock source, where one is connected.
    mock_tools = models.JSONField(default=list, blank=True)
    connect_later = models.JSONField("still needed", default=list, blank=True)
    escalation = models.CharField(
        "hands over when",
        max_length=200,
        blank=True,
        help_text="One line shown in the gallery.",
    )
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.DRAFT
    )
    featured = models.BooleanField(
        default=False, help_text="Show it in the row on the Voice agents page."
    )
    position = models.PositiveIntegerField(
        default=100, help_text="Lower numbers come first."
    )

    class Meta(BaseModel.Meta):
        ordering = ("position", "name")

    def __str__(self) -> str:
        return self.name


class AgentTemplateTest(BaseModel):
    """One starter test an agent made from the template begins with."""

    template = models.ForeignKey(
        AgentTemplate, on_delete=models.CASCADE, related_name="tests"
    )
    instructions = models.CharField("what the caller does", max_length=500)
    expectations = models.CharField("what the agent should do", max_length=500)
    position = models.PositiveIntegerField(default=100)

    class Meta(BaseModel.Meta):
        ordering = ("position", "created_at")

    def __str__(self) -> str:
        return self.instructions[:60]


class AgentStart(BaseModel):
    """One time someone started an agent, for the usage figures in the admin.

    Kept apart from the agent, so deleting an agent does not change history.
    """

    class Method(models.TextChoices):
        BLANK = "blank", "Blank"
        TEMPLATE = "template", "Template"
        DESCRIBED = "described", "Described"

    class Via(models.TextChoices):
        CONSOLE = "console", "New agent in the console"
        STUDIO = "studio", "Existing agent in the studio"
        ASK_KORA = "ask_kora", "Ask Kora"
        API = "api", "API"

    if TYPE_CHECKING:
        organisation_id: UUID

        def get_method_display(self) -> str: ...

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="agent_starts",
    )
    voice_agent_id = models.UUIDField()
    method = models.CharField(max_length=12, choices=Method.choices)
    via = models.CharField(max_length=12, choices=Via.choices)
    # Set when the method is "template".
    template_key = models.CharField(max_length=40, blank=True)
    started_at = models.DateTimeField(default=timezone.now)

    class Meta(BaseModel.Meta):
        ordering = ("-started_at",)
        indexes = [
            models.Index(fields=["started_at"], name="agent_start_at_idx"),
            models.Index(fields=["template_key"], name="agent_start_template_idx"),
        ]

    def __str__(self) -> str:
        return self.template_key or self.get_method_display()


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
