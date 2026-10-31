from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from apps.identity.models import OrganisationMembership, User, UserSessionToken


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    ordering = ("email",)
    list_display = ("email", "full_name", "is_staff", "is_active", "mfa_enabled")
    search_fields = ("email", "full_name")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Profile", {"fields": ("full_name", "phone_number")}),
        (
            "Permissions",
            {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")},
        ),
        ("MFA", {"fields": ("mfa_enabled", "mfa_secret")}),
        ("Dates", {"fields": ("last_login", "last_login_at")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "full_name", "password1", "password2"),
            },
        ),
    )
    filter_horizontal = ("groups", "user_permissions")


@admin.register(OrganisationMembership)
class OrganisationMembershipAdmin(admin.ModelAdmin):
    list_display = ("id", "organisation", "user", "role", "status")
    list_filter = ("role", "status")
    search_fields = ("user__email", "organisation__slug")


@admin.register(UserSessionToken)
class UserSessionTokenAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "expires_at", "is_revoked", "last_used_at")
    list_filter = ("is_revoked",)
