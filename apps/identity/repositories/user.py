"""User and membership persistence."""

from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.identity.models import OrganisationMembership, User, UserSessionToken


class UserRepository(BaseRepository[User]):
    model = User


class MembershipRepository(BaseRepository[OrganisationMembership]):
    model = OrganisationMembership


class SessionTokenRepository(BaseRepository[UserSessionToken]):
    model = UserSessionToken


user_repository = UserRepository()
membership_repository = MembershipRepository()
session_token_repository = SessionTokenRepository()
