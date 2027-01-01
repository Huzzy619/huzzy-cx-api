"""Developer API key listing, creation and revocation."""

import logging
from typing import Any

from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError
from apps.developer.models import APIKey
from apps.developer.repositories import api_key_repository
from apps.developer.schemas import APIKeyRead
from apps.organisations.repositories import organisation_repository

logger = logging.getLogger(__name__)


class ListAPIKeysService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[APIKey]:
        return await api_key_repository.for_organisation(self.organisation_id)


class CreateAPIKeyService(BaseService):
    """Mint a key; the secret is returned once, in this response only."""

    def __init__(
        self,
        *,
        organisation_id,
        user_id,
        name: str,
        scopes: list[str],
        expires_at,
        environment,
    ):
        self.organisation_id = organisation_id
        self.user_id = user_id
        self.name = name
        self.scopes = scopes
        self.expires_at = expires_at
        self.environment = environment

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        organisation = await organisation_repository.aget(pk=self.organisation_id)
        instance, secret = await APIKey.agenerate(
            organisation,
            self.name.strip(),
            self.scopes,
            expires_at=self.expires_at,
            environment=self.environment,
            created_by_id=self.user_id,
        )

        logger.info(
            "api_key.created key_id=%s organisation_id=%s environment=%s",
            instance.id,
            organisation.id,
            instance.environment,
        )

        body = APIKeyRead.from_orm(instance).dict()

        return {**body, "secret": secret}


class RevokeAPIKeyService(BaseService):
    def __init__(self, *, organisation_id, key_id):
        self.organisation_id = organisation_id
        self.key_id = key_id

    async def process(self, *args: Any, **kwargs: Any) -> APIKey:
        key = await api_key_repository.in_organisation(
            organisation_id=self.organisation_id, key_id=self.key_id
        )
        if key is None:
            raise NotFoundError("API key not found.")

        if key.is_active:
            await key.arevoke()
            logger.info(
                "api_key.revoked key_id=%s organisation_id=%s",
                key.id,
                key.organisation_id,
            )

        return key
