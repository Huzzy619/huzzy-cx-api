"""User and membership persistence.

``a*`` methods are for async services. The sync ``lock_*`` methods take row
locks and only run inside an ``atomic_core``.
"""

from django.utils import timezone

from apps.common.base_repository import BaseRepository
from apps.identity.models import (
    DeviceSession,
    OrganisationMembership,
    RevokedAccessToken,
    User,
    UserSessionToken,
)


class UserRepository(BaseRepository[User]):
    model = User

    async def aby_email(self, email: str) -> User | None:
        return await self.model.objects.filter(email__iexact=email).afirst()

    async def aemail_taken(self, email: str) -> bool:
        return await self.model.objects.filter(email__iexact=email).aexists()

    async def aactive_by_id(self, user_id) -> User | None:
        return await self.model.objects.filter(id=user_id, is_active=True).afirst()

    async def aby_id(self, user_id) -> User | None:
        return await self.model.objects.filter(id=user_id).afirst()

    async def alist_names_by_ids(self, user_ids) -> list[User]:
        """Users with only ``id``, ``email`` and ``full_name`` loaded."""

        qs = self.model.objects.filter(id__in=user_ids).only("id", "email", "full_name")
        return [user async for user in qs]

    async def afull_names_by_ids(self, user_ids) -> dict[str, str]:
        """``{str(user id): full_name}`` for the given ids."""

        return {
            str(pk): name
            async for pk, name in self.model.objects.filter(
                pk__in=user_ids
            ).values_list("id", "full_name")
        }

    async def aemail_for_id(self, user_id) -> str | None:
        return (
            await self.model.objects.filter(id=user_id)
            .values_list("email", flat=True)
            .afirst()
        )


class MembershipRepository(BaseRepository[OrganisationMembership]):
    model = OrganisationMembership

    def _with_org(self):
        return self.model.objects.select_related("organisation")

    async def afirst_active_for_user(self, user: User) -> OrganisationMembership | None:
        return await (
            self._with_org()
            .filter(user=user, status=OrganisationMembership.Status.ACTIVE)
            .order_by("created_at")
            .afirst()
        )

    async def alist_active_for_user(self, user: User) -> list[OrganisationMembership]:
        return [
            membership
            async for membership in self._with_org()
            .filter(user=user, status=OrganisationMembership.Status.ACTIVE)
            .order_by("created_at")
        ]

    async def aactive_for_user_and_org(
        self, *, user: User, organisation_id
    ) -> OrganisationMembership | None:
        return (
            await self._with_org()
            .filter(
                user=user,
                organisation_id=organisation_id,
                status=OrganisationMembership.Status.ACTIVE,
            )
            .afirst()
        )

    async def aby_id(self, membership_id) -> OrganisationMembership | None:
        return await self.model.objects.filter(id=membership_id).afirst()

    async def aactive_for_user(
        self, *, membership_id, user: User
    ) -> OrganisationMembership | None:
        return (
            await self._with_org()
            .filter(
                id=membership_id,
                user=user,
                status=OrganisationMembership.Status.ACTIVE,
            )
            .afirst()
        )

    async def aby_invitation_token(self, token: str) -> OrganisationMembership | None:
        return await (
            self.model.objects.select_related("user", "organisation")
            .filter(invitation_token=token)
            .afirst()
        )

    def lock_invitation(self, token: str) -> OrganisationMembership | None:
        return (
            self.model.objects.select_for_update()
            .select_related("user", "organisation")
            .filter(invitation_token=token)
            .first()
        )

    async def alist_for_organisation(
        self, organisation_id
    ) -> list[OrganisationMembership]:
        return [
            membership
            async for membership in self.model.objects.select_related("user")
            .filter(organisation_id=organisation_id)
            .order_by("created_at")
        ]


class SessionTokenRepository(BaseRepository[UserSessionToken]):
    model = UserSessionToken

    def lock_live_by_hash(self, token_hash: str) -> UserSessionToken | None:
        return (
            self.model.objects.select_for_update(of=("self",))
            .select_related(
                "user", "membership", "organisation", "membership__organisation"
            )
            .filter(refresh_token_hash=token_hash, is_revoked=False)
            .first()
        )

    def revoke_for_user_id(self, user_id) -> int:
        """Sign the user out everywhere: every refresh token and every device."""

        DeviceSession.objects.filter(user_id=user_id, revoked_at__isnull=True).update(
            revoked_at=timezone.now()
        )
        return self.model.objects.filter(user_id=user_id, is_revoked=False).update(
            is_revoked=True
        )

    async def arevoke_for_user_id(self, user_id) -> int:
        await DeviceSession.objects.filter(
            user_id=user_id, revoked_at__isnull=True
        ).aupdate(revoked_at=timezone.now())
        return await self.model.objects.filter(
            user_id=user_id, is_revoked=False
        ).aupdate(is_revoked=True)


class RevokedAccessTokenRepository(BaseRepository[RevokedAccessToken]):
    model = RevokedAccessToken

    async def aremember(
        self, *, jti: str, expires_at
    ) -> tuple[RevokedAccessToken, bool]:
        from apps.identity.cache import revoked_token_cache

        result = await self.model.objects.aupdate_or_create(
            jti=jti,
            defaults={"expires_at": expires_at},
        )
        # Write the revocation into the cache so the very next request fails.
        await revoked_token_cache.amark_revoked(jti, expires_at)

        return result


user_repository = UserRepository()
membership_repository = MembershipRepository()
session_token_repository = SessionTokenRepository()
revoked_access_token_repository = RevokedAccessTokenRepository()
