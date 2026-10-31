from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.organisations.models import Organisation


class OrganisationRepository(BaseRepository[Organisation]):
    model = Organisation


organisation_repository = OrganisationRepository()
