"""User and membership persistence."""

from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.identity.models import (
    OrganisationMembership,
    RevokedAccessToken,
    User,
    UserSessionToken,
)


class UserRepository(BaseRepository[User]):
    model = User

    def by_email(self, email: str) -> User | None:
        return self.filter(email__iexact=email).first()

    def email_taken(self, email: str) -> bool:
        return self.exists(email__iexact=email)

    def active_by_id(self, user_id) -> User | None:
        return self.filter_first(id=user_id, is_active=True)

    def profile(self, user_id) -> User | None:
        return self.model.objects.filter(id=user_id).only("email", "full_name").first()

    def create_user(
        self,
        *,
        email: str,
        password: str,
        full_name: str,
        phone_number: str | None,
    ) -> User:
        return User.objects.create_user(
            email=email,
            password=password,
            full_name=full_name,
            phone_number=phone_number,
        )


class MembershipRepository(BaseRepository[OrganisationMembership]):
    model = OrganisationMembership

    def first_active_for_user(self, user: User) -> OrganisationMembership | None:
        return (
            self.filter(
                user=user,
                status=OrganisationMembership.Status.ACTIVE,
                related_objects=["organisation"],
            )
            .order_by("created_at")
            .first()
        )

    def list_active_for_user(self, user: User) -> list[OrganisationMembership]:
        return list(
            self.filter(
                user=user,
                status=OrganisationMembership.Status.ACTIVE,
                related_objects=["organisation"],
            ).order_by("created_at")
        )

    def active_for_user_and_org(
        self, *, user: User, organisation_id
    ) -> OrganisationMembership | None:
        return self.filter(
            user=user,
            organisation_id=organisation_id,
            status=OrganisationMembership.Status.ACTIVE,
            related_objects=["organisation"],
        ).first()

    def by_id(self, membership_id) -> OrganisationMembership | None:
        return self.filter_first(id=membership_id)

    def active_for_user(
        self, *, membership_id, user: User
    ) -> OrganisationMembership | None:
        return self.filter(
            id=membership_id,
            user=user,
            status=OrganisationMembership.Status.ACTIVE,
            related_objects=["organisation"],
        ).first()

    def by_invitation_token(self, token: str) -> OrganisationMembership | None:
        return self.filter(
            invitation_token=token,
            related_objects=["user", "organisation"],
        ).first()

    def lock_invitation(self, token: str) -> OrganisationMembership | None:
        return (
            self.model.objects.select_for_update()
            .select_related("user", "organisation")
            .filter(invitation_token=token)
            .first()
        )

    def list_for_organisation(self, organisation_id) -> list[OrganisationMembership]:
        return list(
            self.filter(
                organisation_id=organisation_id,
                related_objects=["user"],
            ).order_by("created_at")
        )

    def in_organisation(
        self, *, membership_id, organisation_id
    ) -> OrganisationMembership | None:
        return self.filter_first(id=membership_id, organisation_id=organisation_id)


class SessionTokenRepository(BaseRepository[UserSessionToken]):
    model = UserSessionToken

    def live_by_hash(self, token_hash: str) -> UserSessionToken | None:
        return (
            self.model.objects.select_related(
                "user", "membership", "organisation", "membership__organisation"
            )
            .filter(refresh_token_hash=token_hash, is_revoked=False)
            .first()
        )

    def revoke_for_user(self, user) -> int:
        return self.filter(user=user, is_revoked=False).update(is_revoked=True)

    def revoke_for_user_id(self, user_id) -> int:
        return self.filter(user_id=user_id, is_revoked=False).update(is_revoked=True)


class RevokedAccessTokenRepository(BaseRepository[RevokedAccessToken]):
    model = RevokedAccessToken

    def remember(self, *, jti: str, expires_at) -> tuple[RevokedAccessToken, bool]:
        return self.model.objects.update_or_create(
            jti=jti,
            defaults={"expires_at": expires_at},
        )


user_repository = UserRepository()
membership_repository = MembershipRepository()
session_token_repository = SessionTokenRepository()
revoked_access_token_repository = RevokedAccessTokenRepository()
