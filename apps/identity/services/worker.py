"""Service-account client credentials."""

from __future__ import annotations

from typing import Any

from asgiref.sync import sync_to_async
from django.conf import settings
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.developer.repositories import service_account_repository
from apps.identity.tokens import issue_access_token


def mint_worker_token(*, client_id: str, client_secret: str) -> dict:
    account = service_account_repository.authenticate(
        client_id=client_id,
        client_secret=client_secret,
    )
    if account is None or not account.organisation.is_active:
        raise HttpError(401, "Invalid client credentials.")
    ttl = int(getattr(settings, "AUTH_ACCESS_TOKEN_TTL_SECONDS", 900))
    token = issue_access_token(
        subject=account.client_id,
        organisation_id=str(account.organisation_id),
        scopes=list(account.scopes or []),
        is_service=True,
        service_type=account.service_type,
        ttl_seconds=ttl,
    )
    return {
        "access_token": token,
        "expires_in": ttl,
        "organisation_id": str(account.organisation_id),
        "service_type": account.service_type,
        "scopes": list(account.scopes or []),
    }


class MintWorkerTokenService(BaseService):
    def __init__(self, *, client_id: str, client_secret: str):
        self.client_id = client_id
        self.client_secret = client_secret

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(mint_worker_token)(
            client_id=self.client_id,
            client_secret=self.client_secret,
        )
