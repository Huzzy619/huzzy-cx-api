from typing import Any, cast

from django.contrib import admin, messages
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from unfold.decorators import action, display

from apps.common.admin_base import (
    CREATED_FILTER,
    BaseAdmin,
    BaseTabularInline,
    action_redirect,
    admin_change_url,
    confirm_dialog,
    dropdown,
    status_badge,
)
from apps.identity.models import OrganisationMembership
from apps.organisations.models import Organisation


class OrganisationMembershipInline(BaseTabularInline):
    model = OrganisationMembership
    fk_name = "organisation"
    fields = ("user", "role", "status", "joined_at")
    readonly_fields = ("joined_at",)
    autocomplete_fields = ("user",)
    tab = True
    per_page = 20


@admin.register(Organisation)
class OrganisationAdmin(BaseAdmin):
    list_display = (
        "organisation_header",
        "status_label",
        "country_code",
        "default_timezone",
        "retention_days",
        "created_at",
    )
    list_filter = (dropdown("status"), "country_code", CREATED_FILTER)
    search_fields = ("slug", "name", "id", "svix_app_uid", "billing_email")
    readonly_fields = ("id", "created_at", "updated_at")
    fieldsets = (
        (
            "Profile",
            {
                "classes": ["tab"],
                "fields": (
                    "name",
                    "slug",
                    "status",
                    "country_code",
                    "default_timezone",
                    "billing_email",
                ),
            },
        ),
        (
            "Configuration",
            {
                "classes": ["tab"],
                "fields": ("retention_days", "allowed_channels", "metadata"),
            },
        ),
        (
            "Integrations",
            {"classes": ["tab"], "fields": ("svix_app_uid",)},
        ),
        (
            "System",
            {"classes": ["tab"], "fields": ("id", "created_at", "updated_at")},
        ),
    )
    inlines = (OrganisationMembershipInline,)
    actions_row = ("open_org_console",)
    actions_detail = ("open_org_console", "provision_lago_billing")

    status_label = status_badge("status")

    @display(description="Organisation", header=True, ordering="name")
    def organisation_header(self, obj):
        return obj.name, obj.slug, (obj.name or obj.slug)[:2].upper()

    @action(
        description="Open in Org Console", icon="travel_explore", url_path="org-console"
    )
    def open_org_console(self, request, object_id):
        return redirect(reverse("dcr_org_console:detail", args=[object_id]))

    @action(
        description="Provision Lago billing",
        icon="account_balance_wallet",
        url_path="provision-billing",
        permissions=["superuser_ops"],
        dialog=cast(
            Any,
            confirm_dialog(
                "Provision Lago billing",
                "Creates or repairs the Lago customer, subscription and wallet "
                "for this organisation. Safe to re-run.",
                "Provision",
            ),
        ),
    )
    def provision_lago_billing(self, request, form, object_id):
        from apps.common.staff_ops_audit import record_staff_ops_action
        from backoffice.control_room.billing_ops.services import provision_billing

        organisation = get_object_or_404(Organisation, pk=object_id)
        change_url = admin_change_url(organisation)

        try:
            link = provision_billing(organisation)
        except Exception as exc:  # noqa: BLE001
            self.message_user(request, f"Provisioning failed: {exc}", messages.ERROR)
            return action_redirect(request, change_url)

        record_staff_ops_action(
            request=request,
            action="billing.lago.provision",
            resource_type="billing_customer_link",
            resource_id=str(link.id),
            organisation=organisation,
            metadata={"lago_wallet_id": link.lago_wallet_id, "via": "admin"},
        )

        self.message_user(
            request,
            f"Provisioned Lago for {organisation.slug} "
            f"(wallet={link.lago_wallet_id or 'pending'}).",
            messages.SUCCESS,
        )

        return action_redirect(request, change_url)
