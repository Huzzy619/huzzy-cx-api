"""Staff add to the agent template gallery here (ACT-11)."""

from typing import Any

from django import forms
from django.contrib import admin
from django.db.models import Count, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.utils.text import slugify
from unfold.widgets import (
    UnfoldAdminCheckboxSelectMultipleWidget,
    UnfoldAdminTextareaWidget,
)

from apps.activation.catalog import (
    ALWAYS_ON,
    GREETING_MAX,
    MOCK_BANK_TOOL,
    RESERVED_KEYS,
    STARTING_ABILITIES,
    instruction_problems,
)
from apps.activation.models import AgentStart, AgentTemplate, AgentTemplateTest
from apps.common.admin_base import (
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    ReadOnlyAdminMixin,
    date_range,
    dropdown,
)
from backoffice.instructions_editor import InstructionsField

VERIFY = "verify_caller_identity"


def _unused_key(name: str) -> str:
    base = slugify(name).replace("-", "_")[:34] or "template"
    taken = {*RESERVED_KEYS, *AgentTemplate.super_objects.values_list("key", flat=True)}
    key, number = base, 2
    while key in taken:
        key, number = f"{base}_{number}", number + 1

    return key


class AgentTemplateForm(forms.ModelForm):
    system_prompt = InstructionsField(
        label="Instructions",
        help_text=(
            'Start with "You are…", then a heading for each topic with short '
            "bullets, each opening with the situation in bold. To point at an "
            "ability, type its code name from the list below: people see it as a "
            "label."
        ),
    )
    tools = forms.MultipleChoiceField(
        label="Abilities",
        choices=[
            (name, f"{label} ({name}): {summary}")
            for name, (label, summary) in STARTING_ABILITIES.items()
        ],
        initial=list(ALWAYS_ON),
        widget=UnfoldAdminCheckboxSelectMultipleWidget,
        help_text="Handing over and ending the call are always on.",
        required=False,
    )
    mock_tools = forms.MultipleChoiceField(
        label="Mock data",
        choices=[(MOCK_BANK_TOOL, "Transaction lookup in the mock bank")],
        widget=UnfoldAdminCheckboxSelectMultipleWidget,
        help_text=(
            "Added only where the mock bank is connected. Publishing is then "
            "blocked until someone replaces or confirms it."
        ),
        required=False,
    )
    connect_later = forms.CharField(
        label="Still needed",
        widget=UnfoldAdminTextareaWidget(attrs={"rows": 3}),
        help_text="What the business should add or connect. One per line.",
        required=False,
    )

    class Meta:
        model = AgentTemplate
        fields = (
            "name",
            "category",
            "industry",
            "summary",
            "greeting",
            "system_prompt",
            "tools",
            "mock_tools",
            "connect_later",
            "escalation",
            "status",
            "featured",
            "position",
        )
        widgets = {
            "greeting": UnfoldAdminTextareaWidget(
                attrs={"rows": 2, "maxlength": GREETING_MAX}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.connect_later:
            self.initial["connect_later"] = "\n".join(self.instance.connect_later)

    def clean_tools(self) -> list[str]:
        chosen = {*self.cleaned_data["tools"], *ALWAYS_ON}
        if "get_support_case" in chosen:
            chosen.add(VERIFY)  # cases are private, so the caller comes first

        return [name for name in STARTING_ABILITIES if name in chosen]

    def clean_connect_later(self) -> list[str]:
        lines = self.cleaned_data["connect_later"].splitlines()
        return [line.strip() for line in lines if line.strip()]

    def clean(self):
        cleaned = super().clean() or self.cleaned_data
        text = cleaned.get("system_prompt")
        if text and "tools" in cleaned:
            for problem in instruction_problems(text, cleaned["tools"]):
                self.add_error("system_prompt", problem)

        return cleaned


class AgentTemplateTestInline(BaseTabularInline):
    model = AgentTemplateTest
    fields = ("instructions", "expectations", "position")
    verbose_name = "starter test"
    verbose_name_plural = "starter tests (leave empty for five general ones)"
    show_change_link = False


@admin.register(AgentTemplate)
class AgentTemplateAdmin(BaseAdmin):
    form = AgentTemplateForm
    list_display = (
        "name",
        "category",
        "status",
        "featured",
        "position",
        "times_used",
        "updated_at",
    )
    list_editable = ("status", "featured", "position")
    list_filter = (dropdown("status"), dropdown("industry"), "featured")
    search_fields = ("name", "summary", "key")
    readonly_fields = ("key", *TIMESTAMPS)
    inlines = (AgentTemplateTestInline,)
    fieldsets = (
        ("In the gallery", {"fields": ("name", "category", "industry", "summary")}),
        (
            "What the agent starts with",
            {
                "fields": (
                    "greeting",
                    "system_prompt",
                    "tools",
                    "mock_tools",
                    "connect_later",
                    "escalation",
                )
            },
        ),
        (
            "Publishing",
            {
                "fields": ("status", "featured", "position"),
                "description": (
                    "Customers only see published templates. Agents already made "
                    "from a template never change."
                ),
            },
        ),
        ("Record", {"classes": ("collapse",), "fields": ("key", *TIMESTAMPS)}),
    )

    def get_queryset(self, request):
        uses = (
            AgentStart.objects.filter(template_key=OuterRef("key"))
            .order_by()
            .values("template_key")
            .annotate(n=Count("pk"))
            .values("n")
        )
        return super().get_queryset(request).annotate(uses=Coalesce(Subquery(uses), 0))

    @admin.display(description="Times used", ordering="uses")
    def times_used(self, obj):
        return obj.uses

    def save_model(self, request, obj: Any, form, change):
        if not obj.key:
            obj.key = _unused_key(obj.name)
        super().save_model(request, obj, form, change)


@admin.register(AgentStart)
class AgentStartAdmin(ReadOnlyAdminMixin, BaseAdmin):
    """Every start behind the usage figures. Recorded by Kora, never edited."""

    list_display = ("started_at", "organisation", "method", "template_key", "via")
    list_filter = (
        dropdown("method"),
        dropdown("via"),
        date_range("started_at"),
        ORG_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("template_key", "organisation__slug", "voice_agent_id")
