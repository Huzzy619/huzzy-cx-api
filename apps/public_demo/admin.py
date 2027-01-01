"""Staff choose what the home page offers, and see how much it is used."""

from django import forms
from django.contrib import admin
from django.db import transaction
from django.shortcuts import redirect
from unfold.widgets import UnfoldAdminSelectWidget, UnfoldAdminTextareaWidget

from apps.assistant.voices.catalogue import VOICES
from apps.common.admin_base import (
    TIMESTAMPS,
    BaseAdmin,
    BaseStackedInline,
    ReadOnlyAdminMixin,
    date_range,
    dropdown,
    related_dropdown,
)
from apps.public_demo.models import DemoAgent, DemoCall, DemoFact, DemoSettings
from apps.public_demo.services.safety import demo_problems
from workers.public_demo_tasks import publish_demo_agent


class DemoAgentForm(forms.ModelForm):
    suggestions = forms.CharField(
        label="Things to say",
        widget=UnfoldAdminTextareaWidget(attrs={"rows": 3}),
        help_text="Example sentences shown to the visitor. One per line.",
        required=False,
    )
    voice = forms.ChoiceField(
        label="Starting voice",
        choices=[(voice.slug, f"{voice.name}: {voice.character}") for voice in VOICES],
        widget=UnfoldAdminSelectWidget,
    )

    class Meta:
        model = DemoAgent
        fields = (
            "slug",
            "name",
            "business",
            "description",
            "suggestions",
            "voice",
            "greeting",
            "instructions",
            "knows_kora",
            "position",
            "is_active",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.suggestions:
            self.initial["suggestions"] = "\n".join(self.instance.suggestions)

    def clean_suggestions(self) -> list[str]:
        lines = self.cleaned_data["suggestions"].splitlines()
        return [line.strip() for line in lines if line.strip()]


class DemoFactInline(BaseStackedInline):
    model = DemoFact
    fields = ("title", "content")
    extra = 0


@admin.register(DemoAgent)
class DemoAgentAdmin(BaseAdmin):
    form = DemoAgentForm
    inlines = (DemoFactInline,)
    list_display = ("name", "business", "on_home_page", "is_active", "position")
    list_editable = ("is_active", "position")
    search_fields = ("name", "business", "slug")
    list_select_related = ("voice_agent__active_version",)
    readonly_fields = ("on_home_page", *TIMESTAMPS)

    @admin.display(description="Visitors can talk to it")
    def on_home_page(self, obj: DemoAgent) -> str:
        """Whether visitors can see this demo, and if not, the first reason why."""

        if not obj.is_active:
            return "No: hidden"

        version = obj.voice_agent.active_version if obj.voice_agent else None
        if version is None:
            return f"No: {obj.problem or 'getting ready, about a minute'}"

        problems = demo_problems(version.config or {})
        if problems:
            return f"No: {problems[0]}"
        if not DemoSettings.load().is_on:
            return "No: the demo is turned off"

        return f"Yes. {obj.problem}".strip()

    def save_related(self, request, form, formsets, change) -> None:
        """Every save goes live by itself, once its facts are saved too."""

        super().save_related(request, form, formsets, change)
        agent_id = str(form.instance.pk)
        transaction.on_commit(lambda: publish_demo_agent.delay(agent_id))


@admin.register(DemoSettings)
class DemoSettingsAdmin(BaseAdmin):
    fields = (
        "is_on",
        "max_call_seconds",
        "calls_per_visitor",
        "calls_at_once",
        "calls_per_day",
    )

    def changelist_view(self, request, extra_context=None):
        """There is one row, so open it instead of a list."""

        row = DemoSettings.objects.order_by("created_at").first()
        row = row or DemoSettings.objects.create()
        return redirect("admin:public_demo_demosettings_change", row.pk)

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(DemoCall)
class DemoCallAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = ("started_at", "demo_agent", "voice", "ended_at", "end_reason")
    list_filter = (
        related_dropdown("demo_agent"),
        dropdown("end_reason"),
        date_range("started_at"),
    )
    list_select_related = ("demo_agent",)
    exclude = ("end_token_hash", "visitor_hash")
