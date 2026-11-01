"""Identity API schemas."""

from __future__ import annotations

from ninja import Schema
from pydantic import Field


class LoginInput(Schema):
    email: str
    password: str


class MFAChallengeInput(Schema):
    temp_token: str
    totp_code: str = Field(..., min_length=6, max_length=6)


class AuthTokensOut(Schema):
    access_token: str
    token_type: str = "Bearer"
    expires_in: int = 900
    mfa_required: bool = False
    enrollment_required: bool = False
    otpauth_uri: str | None = None
    temp_token: str | None = None


class PrincipalRead(Schema):
    user_id: str | None
    organisation_id: str
    membership_id: str | None = None
    role: str | None
    permissions: list[str]
    is_service: bool = False
    email: str | None = None
    full_name: str = ""


class RegisterInput(Schema):
    email: str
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
    email: str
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
