"""Identity API schemas."""

from __future__ import annotations

from typing import Optional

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
    temp_token: Optional[str] = None


class PrincipalRead(Schema):
    user_id: str | None
    organisation_id: str
    membership_id: str | None = None
    role: str | None
    permissions: list[str]
    is_service: bool = False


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
    joined_at: Optional[str] = None


class LogoutOut(Schema):
    status: str
