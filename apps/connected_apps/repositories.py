"""ORM access for connected apps."""

from datetime import datetime

from django.db.models import QuerySet
from django.utils import timezone

from apps.common.base_repository import BaseRepository
from apps.connected_apps.models import (
    ConnectCode,
    ConnectedApp,
    ConnectedAppsSetting,
    ConnectRefreshToken,
)
from apps.identity.models import OrganisationMembership
from apps.organisations.models import Organisation


class ConnectedAppsSettingRepository(BaseRepository[ConnectedAppsSetting]):
    model = ConnectedAppsSetting

    async def aenabled(self, organisation_id) -> bool:
        return await self.aexists(organisation_id=organisation_id, enabled=True)

    async def aset_enabled(self, organisation_id, enabled: bool) -> None:
        await ConnectedAppsSetting.objects.aupdate_or_create(
            organisation_id=organisation_id, defaults={"enabled": enabled}
        )


class ConnectedAppRepository(BaseRepository[ConnectedApp]):
    model = ConnectedApp

    def working(self, app_id) -> QuerySet[ConnectedApp]:
        """The app, if nothing has ended its access.

        Asked on every request and never cached, so Disconnect, the workspace
        switch and removing a person all take effect at once.
        """

        apps = ConnectedApp.objects.select_related("membership", "organisation")
        return apps.filter(
            pk=app_id,
            revoked_at__isnull=True,
            organisation__status=Organisation.Status.ACTIVE,
            organisation__archived_at__isnull=True,
            organisation__connected_apps_setting__enabled=True,
            membership__status=OrganisationMembership.Status.ACTIVE,
            membership__archived_at__isnull=True,
            membership__user__is_active=True,
        )

    def connected(self, organisation_id, membership_id=None) -> QuerySet[ConnectedApp]:
        """Apps to list, newest first; one person's when ``membership_id`` is given."""

        rows = (
            ConnectedApp.objects.select_related("membership__user")
            .filter(
                organisation_id=organisation_id,
                revoked_at__isnull=True,
                connected_at__isnull=False,
            )
            .order_by("-connected_at")
        )
        return rows.filter(membership_id=membership_id) if membership_id else rows

    async def atouch(self, app_id, *, before: datetime) -> None:
        """Note the use, unless one was noted since ``before``."""

        rows = ConnectedApp.objects.filter(pk=app_id)
        await rows.exclude(last_used_at__gte=before).aupdate(
            last_used_at=timezone.now()
        )


class ConnectCodeRepository(BaseRepository[ConnectCode]):
    model = ConnectCode


class ConnectRefreshTokenRepository(BaseRepository[ConnectRefreshToken]):
    model = ConnectRefreshToken


connected_apps_setting_repository = ConnectedAppsSettingRepository()
connected_app_repository = ConnectedAppRepository()
connect_code_repository = ConnectCodeRepository()
connect_refresh_token_repository = ConnectRefreshTokenRepository()
