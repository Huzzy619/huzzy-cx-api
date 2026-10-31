from apps.common.base_repository import BaseRepository
from apps.integrations.models import SupportCase


class SupportCaseRepository(BaseRepository[SupportCase]):
    model = SupportCase


support_case_repository = SupportCaseRepository()
