from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from unfold.decorators import action, display
from unfold.forms import AdminPasswordChangeForm
from unfold.forms import UserChangeForm as UnfoldUserChangeForm
from unfold.forms import UserCreationForm as UnfoldUserCreationForm

from apps.common.admin_base import (
    ORG_FILTER,
    BaseAdmin,
    BaseTabularInline,
    ReadOnlyAdminMixin,
    ReadOnlyInlineMixin,
    date_range,
    dropdown,
    register_unfold_auth_admins,
    status_badge,
)
from apps.identity.models import (
    MfaFactor,
    OrganisationMembership,
    User,
    UserSessionToken,
)

register_unfold_auth_admins()


class UserCreationForm(UnfoldUserCreationForm):
    class Meta(UnfoldUserCreationForm.Meta):
        model = User
        fields = ("email", "full_name")


class UserChangeForm(UnfoldUserChangeForm):
    class Meta(UnfoldUserChangeForm.Meta):  # type: ignore[misc]
        model = User
        fields = "__all__"


class UserMembershipInline(BaseTabularInline):
    model = OrganisationMembership
    fk_name = "user"
    fields = ("organisation", "role", "status", "joined_at")
    readonly_fields = ("joined_at",)
    autocomplete_fields = ("organisation",)
    tab = True
    per_page = 10


class MfaFactorInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = MfaFactor
    fields = ("kind", "is_default", "destination", "confirmed_at", "last_used_at")
    readonly_fields = fields
    show_change_link = False
    tab = True


class UserSessionInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = UserSessionToken
    fields = ("organisation", "ip_address", "expires_at", "last_used_at", "is_revoked")
    readonly_fields = fields
    ordering = ("-created_at",)
    tab = True
    per_page = 10


@admin.register(User)
class UserAdmin(DjangoUserAdmin, BaseAdmin):
    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm

    ordering = ("email",)
    list_display = (
        "user_header",
        "is_staff",
        "is_superuser",
        "is_active",
        "mfa_enabled",
        "last_login_at",
    )
    list_filter = (
        "is_staff",
        "is_superuser",
        "is_active",
        "mfa_enabled",
        date_range("last_login_at"),
    )
    search_fields = ("email", "full_name", "phone_number")
    readonly_fields = ("id", "created_at", "updated_at", "last_login", "last_login_at")
    fieldsets = (
        (
            "Account",
            {
                "classes": ["tab"],
                "fields": ("email", "password", "full_name", "phone_number"),
            },
        ),
        (
            "Permissions",
            {
                "classes": ["tab"],
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                ),
            },
        ),
        (
            "Security",
            {
                "classes": ["tab"],
                "fields": (
                    "mfa_enabled",
                    "mfa_prompt_snoozed_until",
                    "mfa_prompt_skip_count",
                    "email_verified_at",
                ),
            },
        ),
        (
            "Activity",
            {
                "classes": ["tab"],
                "fields": (
                    "id",
                    "last_login",
                    "last_login_at",
                    "created_at",
                    "updated_at",
                ),
            },
        ),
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
    inlines = (UserMembershipInline, MfaFactorInline, UserSessionInline)

    @display(description="User", header=True, ordering="email")
    def user_header(self, obj):
        initials = "".join(part[0] for part in (obj.full_name or obj.email).split()[:2])
        return obj.full_name or obj.email, obj.email, initials.upper()


@admin.register(OrganisationMembership)
class OrganisationMembershipAdmin(BaseAdmin):
    list_display = (
        "user",
        "organisation",
        "role_label",
        "status_label",
        "joined_at",
    )
    list_filter = (dropdown("role"), dropdown("status"), ORG_FILTER)
    list_select_related = ("user", "organisation")
    search_fields = ("user__email", "user__full_name", "organisation__slug")
    autocomplete_fields = ("organisation", "user")
    readonly_fields = ("id", "created_at", "updated_at", "invited_at", "joined_at")
    exclude = ("invitation_token",)

    role_label = status_badge("role", labels={"owner": "primary", "admin": "info"})
    status_label = status_badge("status")


@admin.register(UserSessionToken)
class UserSessionTokenAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "user",
        "organisation",
        "ip_address",
        "expires_at",
        "last_used_at",
        "is_revoked",
    )
    list_filter = ("is_revoked", ORG_FILTER, date_range("expires_at"))
    list_select_related = ("user", "organisation")
    search_fields = ("user__email", "ip_address")
    exclude = ("refresh_token_hash",)
    actions = ("revoke_sessions",)

    @action(description="Revoke selected sessions", permissions=["superuser_ops"])
    def revoke_sessions(self, request, queryset):
        count = queryset.filter(is_revoked=False).update(is_revoked=True)
        self.message_user(request, f"Revoked {count} session(s).", messages.SUCCESS)
