"""Database access for organisations."""

from apps.common.base_repository import BaseRepository
from apps.organisations.models import Organisation


class OrganisationRepository(BaseRepository[Organisation]):
    model = Organisation

    def slug_taken(self, slug: str) -> bool:
        return self.exists(slug=slug)

    def by_svix_app_uid(self, app_uid: str) -> Organisation | None:
        return self.filter_first(svix_app_uid=app_uid)


organisation_repository = OrganisationRepository()
