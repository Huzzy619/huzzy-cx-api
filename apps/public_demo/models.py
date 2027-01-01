"""The home page demo: its switch and limits, the agents visitors can try, and
each call they made. Staff run all of it from the admin pages.
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from apps.assistant.voices.catalogue import DEFAULT_SLUG
from apps.common.models import BaseModel

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager

LONGEST_CALL_SECONDS = 600


class DemoSettings(BaseModel):
    """The one row of settings. Until someone saves it, the defaults apply."""

    is_on = models.BooleanField(
        "show on the website",
        default=True,
        help_text="Turn off to hide the section and refuse new calls.",
    )
    max_call_seconds = models.PositiveIntegerField(
        "longest call, in seconds",
        default=180,
        validators=[MinValueValidator(30), MaxValueValidator(LONGEST_CALL_SECONDS)],
    )
    calls_per_visitor = models.PositiveIntegerField(
        "calls per visitor a day", default=3
    )
    calls_at_once = models.PositiveIntegerField(default=5)
    calls_per_day = models.PositiveIntegerField(
        "calls a day, all visitors",
        default=150,
        help_text="Every call uses AI credits, so this caps the daily cost.",
    )

    class Meta(BaseModel.Meta):
        verbose_name = "home page demo settings"
        verbose_name_plural = "home page demo settings"

    def __str__(self) -> str:
        return "Home page demo settings"

    @classmethod
    def load(cls) -> DemoSettings:
        return cls.objects.order_by("created_at").first() or cls()

    @classmethod
    async def aload(cls) -> DemoSettings:
        return await cls.objects.order_by("created_at").afirst() or cls()


class DemoAgent(BaseModel):
    """One agent on the home page. Saving it in the admin puts it live."""

    if TYPE_CHECKING:
        voice_agent_id: UUID | None
        facts: RelatedManager[DemoFact]

    slug = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=60, help_text="The tab on the home page.")
    business = models.CharField(
        max_length=80, blank=True, help_text="The invented business it answers for."
    )
    description = models.CharField(
        max_length=200, help_text="One line on what this agent does."
    )
    suggestions = models.JSONField(
        "things to say",
        default=list,
        blank=True,
        help_text="Example sentences shown to the visitor.",
    )
    voice = models.CharField(
        "starting voice",
        max_length=40,
        default=DEFAULT_SLUG,
        help_text="Used unless the visitor picks another.",
    )
    greeting = models.TextField(help_text="The first thing it says.", default="")
    instructions = models.TextField(
        help_text="Who it is, how it speaks and what it must not do.", default=""
    )
    knows_kora = models.BooleanField(
        "knows about Kora",
        default=False,
        help_text="Also answers from our documentation and public plans.",
    )
    # The agent that answers. Ours to manage: see services/publishing.py.
    voice_agent = models.ForeignKey(
        "voice_agents.VoiceAgent",
        on_delete=models.PROTECT,
        related_name="demo_agents",
        null=True,
        blank=True,
        editable=False,
    )
    problem = models.TextField(blank=True, editable=False)
    position = models.PositiveIntegerField(
        default=100, help_text="Lower numbers come first."
    )
    is_active = models.BooleanField("shown", default=True)

    class Meta(BaseModel.Meta):
        ordering = ("position", "name")

    def __str__(self) -> str:
        return self.name


class DemoFact(BaseModel):
    """Something a demo agent knows, such as a sample customer's record."""

    demo_agent = models.ForeignKey(
        DemoAgent, on_delete=models.CASCADE, related_name="facts"
    )
    title = models.CharField(max_length=200)
    content = models.TextField()

    class Meta(BaseModel.Meta):
        ordering = ("created_at",)
        verbose_name = "thing it knows"
        verbose_name_plural = "what it knows"
        constraints = [
            models.UniqueConstraint(
                fields=["demo_agent", "title"], name="demo_fact_title_uniq"
            )
        ]

    def __str__(self) -> str:
        return self.title


class DemoCall(BaseModel):
    """One visitor's call: what the limits count, and what the clean-up closes."""

    class EndReason(models.TextChoices):
        VISITOR = "visitor", "Visitor ended it"
        FINISHED = "finished", "Call finished"
        TIME_LIMIT = "time_limit", "Time limit"
        # Our side could not start it, so it does not count towards the limits.
        NOT_STARTED = "not_started", "Could not start"

    if TYPE_CHECKING:
        demo_agent_id: UUID

    demo_agent = models.ForeignKey(
        DemoAgent, on_delete=models.PROTECT, related_name="calls"
    )
    # The call's id and its room share this name.
    call_name = models.CharField(max_length=64, unique=True)
    visitor_hash = models.CharField(max_length=64, blank=True)
    end_token_hash = models.CharField(max_length=64)
    voice = models.CharField(max_length=40)
    started_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)
    end_reason = models.CharField(max_length=20, choices=EndReason.choices, blank=True)
    # When what was said, and the visitor's hash, were deleted.
    text_deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        ordering = ("-started_at",)
        indexes = [
            models.Index(
                fields=["visitor_hash", "started_at"], name="demo_call_visitor_idx"
            ),
            models.Index(fields=["started_at"], name="demo_call_started_idx"),
            models.Index(
                fields=["started_at"],
                condition=models.Q(ended_at__isnull=True),
                name="demo_call_open_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.call_name
