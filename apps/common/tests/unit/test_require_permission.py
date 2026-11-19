"""The permission decorator must guard a route before its body runs."""

from types import SimpleNamespace

import pytest

from apps.common.exceptions import PermissionDeniedError
from apps.common.security import SecurityContext, require_permission


def _request(*scopes: str):
    return SimpleNamespace(
        auth=SecurityContext(
            user_id="user-1",
            organisation_id="organisation-1",
            membership_id="membership-1",
            role="agent",
            scopes=list(scopes),
        )
    )


async def test_async_denied_does_not_run_body():
    called = False

    @require_permission("interactions:read")
    async def route(request):
        nonlocal called
        called = True
        return "body"

    with pytest.raises(PermissionDeniedError) as exc:
        await route(_request())

    assert exc.value.http_status == 403
    assert exc.value.code == "permission_denied"
    assert called is False


async def test_async_allowed_runs_body():
    called = False

    @require_permission("interactions:read")
    async def route(request):
        nonlocal called
        called = True
        return "body"

    assert await route(_request("interactions:read")) == "body"
    assert called is True


def test_sync_denied_does_not_run_body():
    called = False

    @require_permission("interactions:read")
    def route(request):
        nonlocal called
        called = True
        return "body"

    with pytest.raises(PermissionDeniedError):
        route(_request("interactions:write"))

    assert called is False


def test_sync_allowed_runs_body():
    @require_permission("interactions:read")
    def route(request):
        return "body"

    assert route(_request("interactions:read")) == "body"
