from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.developer.models import APIKey, ServiceAccount


class ServiceAccountRepository(BaseRepository[ServiceAccount]):
    model = ServiceAccount


class APIKeyRepository(BaseRepository[APIKey]):
    model = APIKey


service_account_repository = ServiceAccountRepository()
api_key_repository = APIKeyRepository()
