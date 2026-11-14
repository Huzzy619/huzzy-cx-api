from django.contrib import admin

from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    dropdown,
)
from apps.customers.models import Customer, CustomerIdentifier


class CustomerIdentifierInline(BaseTabularInline):
    model = CustomerIdentifier
    fields = ("identifier_type", "normalized_value", "verified_at")
    readonly_fields = ("verified_at",)
    show_change_link = False
    tab = True


@admin.register(Customer)
class CustomerAdmin(BaseAdmin):
    list_display = ("display_name", "organisation", "external_reference", "created_at")
    list_filter = (ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation",)
    search_fields = (
        "display_name",
        "external_reference",
        "identifiers__normalized_value",
    )
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation",)
    inlines = (CustomerIdentifierInline,)


@admin.register(CustomerIdentifier)
class CustomerIdentifierAdmin(BaseAdmin):
    list_display = (
        "normalized_value",
        "identifier_type",
        "customer",
        "organisation",
        "verified_at",
    )
    list_filter = (dropdown("identifier_type"), ORG_FILTER)
    list_select_related = ("organisation", "customer")
    search_fields = ("normalized_value", "customer__display_name")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation", "customer")
