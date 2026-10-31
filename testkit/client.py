"""Authenticated test client for django-ninja routers."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from ninja.testing import TestClient

from apps.identity.tokens import issue_access_token


class AuthenticatedTestClient(TestClient):
    """TestClient that can attach a Kora access JWT for a membership."""

    def request(  # type: ignore[override]
        self,
        method: str,
        path: str,
        data: Any = None,
        json: Any = None,
        *,
        user_id: str | UUID | None = None,
        organisation_id: str | UUID | None = None,
        role: str | None = None,
        membership_id: str | UUID | None = None,
        scopes: list[str] | None = None,
        empty_bearer_token: bool = False,
        query_params: dict | None = None,
        **request_params: Any,
    ):
        headers: dict[str, str] = dict(request_params.pop("headers", {}) or {})
        if empty_bearer_token:
            headers["Authorization"] = "Bearer "
        elif user_id and organisation_id:
            token = issue_access_token(
                subject=str(user_id),
                organisation_id=str(organisation_id),
                role=role,
                membership_id=str(membership_id) if membership_id else None,
                scopes=scopes,
            )
            headers["Authorization"] = f"Bearer {token}"

        request_params["headers"] = headers
        if query_params:
            query_string = "&".join(f"{k}={v}" for k, v in query_params.items())
            path = f"{path}?{query_string}"
        return super().request(method, path, data, json, **request_params)
