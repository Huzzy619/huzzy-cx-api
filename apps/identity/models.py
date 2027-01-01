"""Human identity, membership and revocable session tokens."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.db import models
from django.utils import timezone

from apps.common.models import BaseModel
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

    async def acreate_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("Email address is mandatory.")

        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)

        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()

        await user.asave(using=self._db)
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


class User(AbstractBaseUser, PermissionsMixin, BaseModel):
    email = models.EmailField(unique=True, max_length=255, db_index=True)
    full_name = models.CharField(max_length=255)
    phone_number = models.CharField(max_length=32, blank=True, null=True)
    is_active = models.BooleanField(default=True, db_index=True)
    is_staff = models.BooleanField(default=False)
    # True while the user has at least one confirmed MfaFactor.
    mfa_enabled = models.BooleanField(default=False)
    # Legacy plaintext TOTP secret. Migrated into an encrypted MfaFactor.
    mfa_secret = models.CharField(max_length=64, blank=True, null=True)
    mfa_prompt_snoozed_until = models.DateTimeField(null=True, blank=True)
    mfa_prompt_skip_count = models.PositiveIntegerField(default=0)
    mfa_prompt_last_shown_at = models.DateTimeField(null=True, blank=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    last_login_at = models.DateTimeField(null=True, blank=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    def __str__(self) -> str:
        return self.email

    async def acheck_password(self, raw_password: str) -> bool:
        from asgiref.sync import sync_to_async

        return await sync_to_async(self.check_password)(raw_password)


class OrganisationMembership(BaseModel):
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

    if TYPE_CHECKING:
        organisation_id: UUID
        user_id: UUID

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

    class Meta(BaseModel.Meta):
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


class MfaFactor(BaseModel):
    if TYPE_CHECKING:
        credential_id: UUID | None

    """A second sign-in step. Unconfirmed rows are pending enrollments."""

    class Kind(models.TextChoices):
        TOTP = "totp", "Authenticator app"
        EMAIL = "email", "Email code"
        SMS = "sms", "SMS code"
        PASSKEY = "passkey", "Passkey"

    if TYPE_CHECKING:
        user_id: UUID

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="mfa_factors")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    is_default = models.BooleanField(default=False)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    # Fernet-encrypted TOTP secret.
    secret_encrypted = models.TextField(blank=True, default="")
    # Last accepted TOTP time step, for replay protection.
    last_used_timecode = models.BigIntegerField(null=True, blank=True)
    # Phone number for SMS factors.
    destination = models.CharField(max_length=32, blank=True, default="")
    credential = models.OneToOneField(
        "WebAuthnCredential",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="factor",
    )

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(fields=["user", "kind"], name="mfa_factor_user_kind_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.user_id}:{self.kind}"

    @property
    def is_confirmed(self) -> bool:
        return self.confirmed_at is not None


class WebAuthnCredential(BaseModel):
    if TYPE_CHECKING:
        user_id: UUID

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="webauthn_credentials"
    )
    credential_id = models.CharField(max_length=1024, unique=True)
    public_key = models.TextField()
    sign_count = models.PositiveBigIntegerField(default=0)
    transports = models.JSONField(default=list, blank=True)
    name = models.CharField(max_length=80, default="Passkey")
    last_used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.user_id}:{self.name}"


class OneTimeCode(BaseModel):
    """A hashed, single-use code sent by email or SMS."""

    class Purpose(models.TextChoices):
        VERIFY_EMAIL = "verify_email", "Verify email"
        LOGIN = "login", "Sign-in challenge"
        RESET_PASSWORD = "reset_password", "Reset password"
        MFA_SETUP = "mfa_setup", "Confirm MFA method"

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        SMS = "sms", "SMS"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CONSUMED = "consumed", "Consumed"
        SUPERSEDED = "superseded", "Superseded"
        LOCKED = "locked", "Locked"
        EXPIRED = "expired", "Expired"

    if TYPE_CHECKING:
        user_id: UUID

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="one_time_codes"
    )
    purpose = models.CharField(max_length=20, choices=Purpose.choices)
    channel = models.CharField(max_length=8, choices=Channel.choices)
    code_hash = models.CharField(max_length=64)
    # Optional link token (password reset links), hashed the same way.
    token_hash = models.CharField(max_length=64, blank=True, default="", db_index=True)
    destination = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PENDING
    )
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["user", "purpose", "status"],
                name="otp_user_purpose_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user_id}:{self.purpose}:{self.status}"


class RevokedAccessToken(models.Model):
    """Access-token ids rejected until they would have expired anyway."""

    jti = models.CharField(primary_key=True, max_length=64)
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.jti


class DeviceSession(BaseModel):
    """One signed-in device (a phone install or a browser) for a user (MOB-BE-11).

    Every refresh-token row of a sign-in carries the same device session, so
    revoking the device revokes the whole refresh family. Mobile rows are keyed
    by the app's install id; web rows get one per browser sign-in.
    """

    if TYPE_CHECKING:
        user_id: UUID
        organisation_id: UUID | None

    class Kind(models.TextChoices):
        WEB = "web", "Web"
        MOBILE = "mobile", "Mobile app"

    class Platform(models.TextChoices):
        WEB = "web", "Web"
        IOS = "ios", "iOS"
        ANDROID = "android", "Android"

    class Integrity(models.TextChoices):
        UNKNOWN = "unknown", "Not checked"
        VERIFIED = "verified", "Genuine app on a genuine device"
        FAILED = "failed", "Check failed"
        UNAVAILABLE = "unavailable", "Check not available"

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="device_sessions"
    )
    # Organisation active on the device's latest sign-in or switch.
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="device_sessions",
        null=True,
        blank=True,
    )
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.WEB)
    platform = models.CharField(
        max_length=16, choices=Platform.choices, default=Platform.WEB
    )
    # App install id for mobile; random per sign-in for web.
    device_id = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=120, blank=True)
    app_version = models.CharField(max_length=32, blank=True)
    user_agent = models.TextField(blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    last_seen_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # App Attest (iOS) or Play Integrity (Android) result: a signal, never a
    # block (MOB-BE-61, MOB-SEC-45).
    integrity = models.CharField(
        max_length=16, choices=Integrity.choices, default=Integrity.UNKNOWN
    )
    # Provider and what it said, e.g. {"provider": "play_integrity",
    # "reason": "device_integrity"}. No tokens or keys.
    integrity_detail = models.JSONField(default=dict, blank=True)
    integrity_checked_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [models.Index(fields=["user", "device_id"])]

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    def __str__(self) -> str:
        return f"device:{self.user_id}:{self.platform}"


class UserSessionToken(BaseModel):
    if TYPE_CHECKING:
        user_id: UUID

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="sessions")
    refresh_token_hash = models.CharField(max_length=64, unique=True, db_index=True)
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
    # The device this refresh family belongs to (null for rows issued before devices).
    device_session = models.ForeignKey(
        DeviceSession,
        on_delete=models.SET_NULL,
        related_name="tokens",
        null=True,
        blank=True,
    )

    def __str__(self) -> str:
        return f"session:{self.user_id}"
