from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.organisations.models import Organisation


class OrganisationRepository(BaseRepository[Organisation]):
    model = Organisation

    def slug_taken(self, slug: str) -> bool:
        return self.exists(slug=slug)


organisation_repository = OrganisationRepository()
