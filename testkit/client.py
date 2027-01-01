"""Authenticated test clients for django-ninja routers.

Both clients call the operation directly (no URL conf, no middleware), as the
django-ninja testing guide recommends. Paths may be written as the browser
sees them (``/api/v1/<org>/...``) or relative to the API root; either way the
request carries the full ``/api/v1`` path so tenant checks in
``apps.common.org_path`` behave as they do in production.
"""

import inspect
from typing import Any, cast
from uuid import UUID

from asgiref.sync import sync_to_async
from ninja.testing import TestAsyncClient, TestClient
from ninja.testing.client import NinjaResponse

from apps.identity.tokens import issue_access_token

API_PREFIX = "/api/v1"


class _KoraClientMixin:
    def __init__(
        self, router_or_app=None, *, token: str | None = None, **kwargs: Any
    ) -> None:
        if router_or_app is None:
            from config.api import api

            router_or_app = api

        self.default_token = token
        super().__init__(router_or_app, **kwargs)  # type: ignore[call-arg]

    def _kora_params(
        self,
        path: str,
        *,
        token: str | None = None,
        user_id: str | UUID | None = None,
        organisation_id: str | UUID | None = None,
        role: str | None = None,
        membership_id: str | UUID | None = None,
        scopes: list[str] | None = None,
        empty_bearer_token: bool = False,
        **request_params: Any,
    ) -> tuple[str, dict[str, Any]]:
        headers: dict[str, str] = dict(request_params.pop("headers", {}) or {})

        if token is None and not (user_id and organisation_id):
            token = self.default_token

        if empty_bearer_token:
            headers["Authorization"] = "Bearer "
        elif token is not None:
            headers["Authorization"] = f"Bearer {token}"
        elif user_id and organisation_id:
            access = issue_access_token(
                subject=str(user_id),
                organisation_id=str(organisation_id),
                role=role,
                membership_id=str(membership_id) if membership_id else None,
                scopes=scopes,
            )
            headers["Authorization"] = f"Bearer {access}"

        request_params["headers"] = {
            key.upper().replace("-", "_"): value for key, value in headers.items()
        }
        request_params.setdefault("correlation_id", "corr_test")

        if path.startswith(API_PREFIX + "/"):
            path = path[len(API_PREFIX) :]

        return path, request_params

    def _build_request(self, method, path, data, request_params):
        request = TestClient._build_request(
            cast(TestClient, self), method, path, data, request_params
        )
        full = API_PREFIX + "/" + path.split("?")[0].lstrip("/")
        request.path = full
        request.path_info = full

        return request


class AuthenticatedTestClient(_KoraClientMixin, TestClient):
    """Sync client for sync operations."""

    def request(  # type: ignore[override]
        self,
        method: str,
        path: str,
        data: Any = None,
        json: Any = None,
        **request_params: Any,
    ):
        path, request_params = self._kora_params(path, **request_params)
        return super().request(method, path, data, json, **request_params)


class AuthenticatedTestAsyncClient(_KoraClientMixin, TestAsyncClient):
    """Async client: ``await client.get(...)`` from ``async def`` tests.

    Pass ``token=`` for a ready-made bearer token, or ``user_id`` +
    ``organisation_id`` (+ ``role``/``membership_id``/``scopes``) to mint one.
    Like Django's client, it keeps cookies the API sets (``client.cookies``)
    and sends them on later requests.
    """

    async def request(  # type: ignore[override]
        self,
        method: str,
        path: str,
        data: Any = None,
        json: Any = None,
        **request_params: Any,
    ):
        path, request_params = self._kora_params(path, **request_params)
        response = await super().request(method, path, data, json, **request_params)
        self._store_cookies(response)

        return response

    def _store_cookies(self, response) -> None:
        for name, morsel in response.cookies.items():
            if morsel.value == "" or str(morsel["max-age"]) == "0":
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = morsel.value

    async def _call(self, func, request, kwargs):
        if inspect.iscoroutinefunction(func):
            return await super()._call(func, request, kwargs)
        # Operations not yet converted to async; the guardrail check bans
        # new ones.
        return NinjaResponse(await sync_to_async(func)(request, **kwargs))
