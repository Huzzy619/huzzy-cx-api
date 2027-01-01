"""Database access for service accounts, API keys and webhook health."""

from apps.common.base_repository import BaseRepository
from apps.developer.models import APIKey, ServiceAccount, WebhookHealth


class ServiceAccountRepository(BaseRepository[ServiceAccount]):
    model = ServiceAccount

    def authenticate(self, *, client_id: str, client_secret: str):
        return ServiceAccount.authenticate(
            client_id=client_id,
            client_secret=client_secret,
        )


class APIKeyRepository(BaseRepository[APIKey]):
    model = APIKey

    async def for_organisation(self, organisation_id) -> list[APIKey]:
        return [key async for key in self.filter(organisation_id=organisation_id)]

    async def in_organisation(self, *, organisation_id, key_id) -> APIKey | None:
        return await self.afilter_first(pk=key_id, organisation_id=organisation_id)


class WebhookHealthRepository(BaseRepository[WebhookHealth]):
    model = WebhookHealth

    async def for_organisation(self, organisation_id) -> WebhookHealth | None:
        return await self.afilter_first(organisation_id=organisation_id)

    def lock_or_create(self, organisation) -> WebhookHealth:
        """Sync; only inside an ``atomic_core``."""

        health, _ = self.get_or_create(organisation=organisation)
        return self.lock_self(health)


service_account_repository = ServiceAccountRepository()
api_key_repository = APIKeyRepository()
webhook_health_repository = WebhookHealthRepository()
