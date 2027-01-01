"""Signing AI apps in, with Kora as the login behind FastMCP's OAuth proxy.

The app registers with FastMCP and gets FastMCP's token. FastMCP keeps Kora's
own token to itself and checks it with ``KoraTokenVerifier`` on every request.
"""

import logging
from dataclasses import asdict
from typing import Any

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from fastmcp.server.auth import AccessToken, OAuthProxy, TokenVerifier
from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from key_value.aio.protocols import AsyncKeyValue
from key_value.aio.stores.redis import RedisStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

from apps.common.security import SecurityContext
from apps.connected_apps.services import grants
from apps.connected_apps.services.connecting import CLIENT_ID

logger = logging.getLogger(__name__)

# One scope: what a person may do follows their role in Kora, not a scope.
SCOPE = "workspace"
UNUSED_REGISTRATION_SECONDS = 7 * 24 * 3600


class KoraTokenVerifier(TokenVerifier):
    """Reads Kora's token and looks the person up as they are now."""

    def __init__(self) -> None:
        super().__init__(required_scopes=[SCOPE])

    async def verify_token(self, token: str) -> AccessToken | None:
        grant = await grants.principal_for_token(token)
        if grant is None:
            return None

        await grants.record_use(grant.app_id)

        return AccessToken(
            token=token,
            client_id=CLIENT_ID,
            scopes=[SCOPE],
            expires_at=int(grant.expires_at.timestamp()),
            subject=grant.principal.user_id,
            claims={
                "app_id": grant.app_id,
                "app_name": grant.app_name,
                "timezone": grant.timezone,
                "principal": asdict(grant.principal),
            },
        )


def principal_of(token: AccessToken) -> SecurityContext:
    return SecurityContext(**token.claims["principal"])


class KoraSignIn(OAuthProxy):
    """FastMCP's proxy, which also tells Kora what the app calls itself."""

    async def exchange_authorization_code(self, client: Any, authorization_code: Any):
        tokens = await super().exchange_authorization_code(client, authorization_code)
        access = await self.load_access_token(tokens.access_token)
        if access is not None and access.claims and client.client_name:
            await grants.record_name(access.claims["app_id"], client.client_name)

        return tokens


def sign_in(storage: AsyncKeyValue | None = None) -> KoraSignIn:
    for name in ("MCP_CLIENT_SECRET", "MCP_SIGNING_KEY", "MCP_STORAGE_KEY"):
        if len(getattr(settings, name)) < 32:
            raise ImproperlyConfigured(f"{name} must be at least 32 characters.")

    api = settings.MCP_KORA_API_URL.rstrip("/")
    return KoraSignIn(
        upstream_authorization_endpoint=f"{settings.FRONTEND_URL.rstrip('/')}/connect",
        upstream_token_endpoint=f"{api}/api/v1/connect/token",
        upstream_revocation_endpoint=f"{api}/api/v1/connect/revoke",
        upstream_client_id=CLIENT_ID,
        upstream_client_secret=settings.MCP_CLIENT_SECRET,
        token_verifier=KoraTokenVerifier(),
        base_url=settings.MCP_PUBLIC_URL,
        client_storage=storage or _encrypted_redis(),
        jwt_signing_key=settings.MCP_SIGNING_KEY,
        client_registration_ttl_seconds=UNUSED_REGISTRATION_SECONDS,
        # Always ask: this page shows which app is connecting and where to.
        require_authorization_consent=True,
    )


def _encrypted_redis() -> AsyncKeyValue:
    key = derive_jwt_key(
        low_entropy_material=settings.MCP_STORAGE_KEY, salt="kora-mcp-storage"
    )
    return FernetEncryptionWrapper(
        key_value=RedisStore(url=settings.REDIS_URL, default_collection="kora-mcp"),
        fernet=Fernet(key),
        # After a key change, old entries read as missing and apps sign in again.
        raise_on_decryption_error=False,
    )
