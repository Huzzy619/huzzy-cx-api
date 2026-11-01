"""Human identity, membership and revocable session tokens."""

from __future__ import annotations

from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.db import models
from django.utils import timezone

from apps.common.models import TimestampedModel, UUIDModel
from apps.organisations.models import Organisation


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("Email address is mandatory.")
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)
        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")
        return self.create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin, UUIDModel, TimestampedModel):
    email = models.EmailField(unique=True, max_length=255, db_index=True)
    full_name = models.CharField(max_length=255)
    phone_number = models.CharField(max_length=32, blank=True, null=True)
    is_active = models.BooleanField(default=True, db_index=True)
    is_staff = models.BooleanField(default=False)
    mfa_enabled = models.BooleanField(default=False)
    mfa_secret = models.CharField(max_length=64, blank=True, null=True)
    last_login_at = models.DateTimeField(null=True, blank=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    def __str__(self) -> str:
        return self.email


class OrganisationMembership(UUIDModel, TimestampedModel):
    class Role(models.TextChoices):
        OWNER = "owner", "Organisation Owner"
        ADMIN = "admin", "Contact Centre Administrator"
        SUPERVISOR = "supervisor", "Supervisor"
        AGENT = "agent", "Escalation Agent"
        QUALITY_ANALYST = "qa", "Quality & Compliance Reviewer"
        FINANCE_APPROVER = "finance", "Financial Approver"

    class Status(models.TextChoices):
        INVITED = "invited", "Invited"
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"
        OFFBOARDED = "offboarded", "Offboarded"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="memberships",
        db_index=True,
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="memberships",
        db_index=True,
    )
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.AGENT,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
    )
    invitation_token = models.CharField(
        max_length=128, blank=True, null=True, unique=True
    )
    invited_at = models.DateTimeField(null=True, blank=True)
    joined_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "user"],
                name="unique_org_user_membership",
            )
        ]
        indexes = [
            models.Index(
                fields=["user", "status"],
                name="membership_user_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user_id}@{self.organisation_id} ({self.role})"

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.ACTIVE


class RevokedAccessToken(models.Model):
    """Access-token ids rejected until they would have expired anyway."""

    jti = models.CharField(primary_key=True, max_length=64)
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.jti


class UserSessionToken(UUIDModel, TimestampedModel):
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="sessions"
    )
    refresh_token_hash = models.CharField(
        max_length=64, unique=True, db_index=True
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)
    expires_at = models.DateTimeField(db_index=True)
    is_revoked = models.BooleanField(default=False, db_index=True)
    last_used_at = models.DateTimeField(default=timezone.now)
    # Active tenant bound when the session was issued (for refresh rotation).
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="user_sessions",
        null=True,
        blank=True,
    )
    membership = models.ForeignKey(
        OrganisationMembership,
        on_delete=models.CASCADE,
        related_name="sessions",
        null=True,
        blank=True,
    )

    def __str__(self) -> str:
        return f"session:{self.user_id}"
