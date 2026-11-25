"""Identity API schemas."""

from typing import Literal

from ninja import Schema
from pydantic import EmailStr, Field


class LoginInput(Schema):
    email: EmailStr
    password: str


class MFAChallengeInput(Schema):
    temp_token: str
    method: str | None = None
    code: str = Field("", max_length=12)
    # Legacy authenticator-only field.
    totp_code: str | None = Field(None, max_length=12)


class MfaSendInput(Schema):
    temp_token: str
    method: str


class MfaSendOut(Schema):
    sent: bool
    method: str
    destination: str
    resend_in: int


class TempTokenInput(Schema):
    temp_token: str


class PasskeyLoginInput(Schema):
    temp_token: str
    credential: dict


class AuthTokensOut(Schema):
    access_token: str
    token_type: str = "Bearer"
    expires_in: int = 900
    mfa_required: bool = False
    temp_token: str | None = None
    methods: list[str] = []
    default_method: str | None = None
    masked_email: str | None = None
    masked_phone: str | None = None
    mfa_setup_prompt: bool = False
    email_verified: bool = False


class PrincipalRead(Schema):
    user_id: str | None
    organisation_id: str
    membership_id: str | None = None
    role: str | None
    permissions: list[str]
    is_service: bool = False
    email: str | None = None
    full_name: str = ""
    phone_number: str | None = None
    mfa_enabled: bool = False
    mfa_setup_prompt: bool = False
    email_verified: bool = False


class MfaFactorOut(Schema):
    id: str
    kind: str
    label: str
    is_default: bool
    created_at: str
    last_used_at: str | None = None


class MfaStatusOut(Schema):
    enabled: bool
    factors: list[MfaFactorOut]
    setup_prompt: bool
    snoozed_until: str | None = None
    skip_count: int = 0
    snooze_options: list[int]


class TotpSetupOut(Schema):
    factor_id: str
    otpauth_uri: str
    secret: str
    secret_grouped: str
    issuer: str
    account_name: str
    digits: int = 6
    period: int = 30
    algorithm: str = "SHA1"


class CodeInput(Schema):
    code: str = Field(..., min_length=4, max_length=12)


class CodeFactorStartInput(Schema):
    phone_number: str | None = None


class CodeFactorStartOut(Schema):
    factor_id: str
    method: str
    destination: str


class PasskeyRegisterInput(Schema):
    credential: dict
    name: str = ""


class FactorRemoveInput(Schema):
    password: str | None = None
    code: str | None = None


class FactorUpdateInput(Schema):
    is_default: bool | None = None
    name: str | None = None


class SnoozeInput(Schema):
    days: int


class SnoozeOut(Schema):
    snoozed_until: str
    skip_count: int


class ForgotPasswordInput(Schema):
    email: EmailStr


class ResetPasswordInput(Schema):
    new_password: str
    token: str | None = None
    email: EmailStr | None = None
    code: str | None = None


class EmailVerifyInput(Schema):
    email: EmailStr
    code: str = Field(..., min_length=4, max_length=12)


class CheckEmailInput(Schema):
    email: EmailStr


class EmailAvailabilityOut(Schema):
    available: bool
    detail: str = ""


class StatusOut(Schema):
    status: str
    detail: str = ""


class ProfileUpdate(Schema):
    full_name: str | None = None
    phone_number: str | None = None


class PasswordChange(Schema):
    current_password: str
    new_password: str


class RegisterInput(Schema):
    email: EmailStr
    password: str
    full_name: str
    organisation_name: str
    phone_number: str | None = None
    country_code: str = "NG"


class OrganisationChoice(Schema):
    organisation_id: str
    organisation_name: str
    organisation_slug: str
    membership_id: str
    role: str
    status: str


class SwitchOrganisationInput(Schema):
    organisation_id: str


class InvitationPreview(Schema):
    organisation_name: str
    organisation_slug: str
    email: str
    full_name: str
    role: str


class AcceptInvitationInput(Schema):
    token: str
    password: str
    full_name: str | None = None


class WorkerTokenInput(Schema):
    client_id: str
    client_secret: str


class WorkerTokenOut(Schema):
    access_token: str
    token_type: str = "Bearer"
    expires_in: int
    organisation_id: str
    service_type: str
    scopes: list[str]


class UserInviteInput(Schema):
    email: EmailStr
    role: str
    full_name: str


class MembershipOut(Schema):
    id: str
    email: str
    full_name: str
    role: str
    status: str
    joined_at: str | None = None
    invitation_token: str | None = None


class LogoutOut(Schema):
    status: str


class OrganisationUpdate(Schema):
    name: str | None = None
    country_code: str | None = None
    default_timezone: str | None = None
    # Empty string clears the billing contact; omit/null leaves it unchanged.
    billing_email: EmailStr | Literal[""] | None = None
