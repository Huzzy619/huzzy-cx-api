from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.developer.models import APIKey, ServiceAccount


class ServiceAccountRepository(BaseRepository[ServiceAccount]):
    model = ServiceAccount

    def authenticate(self, *, client_id: str, client_secret: str):
        return ServiceAccount.authenticate(
            client_id=client_id,
            client_secret=client_secret,
        )


class APIKeyRepository(BaseRepository[APIKey]):
    model = APIKey


service_account_repository = ServiceAccountRepository()
api_key_repository = APIKeyRepository()
