"""Idempotency-Key middleware (MOB-BE-05)."""

import json
import uuid

import pytest
from django.http import JsonResponse
from django.test import RequestFactory, override_settings

from apps.common import redis_sync
from apps.common.idempotency import IdempotencyMiddleware, covered
from testkit.tokens import issue_hs256_token

SECRET = "idempotency-test-secret"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)
ORG = "11111111-1111-1111-1111-111111111111"
OFFER = f"/api/v1/{ORG}/workspace/offers/22222222-2222-2222-2222-222222222222/accept"

pytestmark = pytest.mark.django_db


class CountingView:
    def __init__(self, status=200):
        self.calls = 0
        self.status = status

    def __call__(self, request):
        self.calls += 1
        return JsonResponse({"call": self.calls}, status=self.status)


def _token(subject=None):
    return issue_hs256_token(
        subject=subject or str(uuid.uuid4()), organisation_id=ORG, secret=SECRET
    )


def _post(token, key, body=b'{"a":1}', path=OFFER):
    return RequestFactory().post(
        path,
        data=body,
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_IDEMPOTENCY_KEY=key,
    )


def _key():
    return f"k-{uuid.uuid4().hex}"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (OFFER, True),
        (f"/api/v1/{ORG}/workspace/offers/x/reject", True),
        (f"/api/v1/{ORG}/workspace/interactions/x/wrap-up", True),
        (f"/api/v1/{ORG}/interactions/x/messages", True),
        (f"/api/v1/{ORG}/interactions/x/interventions", True),
        (f"/api/v1/{ORG}/interactions/x/assignments/y/accept", True),
        (f"/api/v1/{ORG}/actions/x/approve", True),
        (f"/api/v1/{ORG}/interactions/x", False),
        ("/api/v1/auth/login", False),
    ],
)
def test_covered_routes(path, expected):
    assert covered(path) is expected


@override_settings(**AUTH)
def test_duplicate_is_replayed_not_reprocessed():
    view = CountingView(status=201)
    middleware = IdempotencyMiddleware(view)
    token, key = _token(), _key()

    first = middleware(_post(token, key))
    second = middleware(_post(token, key))
    assert view.calls == 1
    assert first.status_code == second.status_code == 201
    assert json.loads(second.content) == {"call": 1}
    assert second["Idempotent-Replayed"] == "true"


@override_settings(**AUTH)
def test_same_key_with_another_body_is_rejected():
    middleware = IdempotencyMiddleware(CountingView())
    token, key = _token(), _key()
    middleware(_post(token, key))
    reused = middleware(_post(token, key, body=b'{"a":2}'))
    assert reused.status_code == 422
    assert json.loads(reused.content)["code"] == "idempotency_key_reused"


@override_settings(**AUTH)
def test_another_user_never_sees_my_stored_response():
    view = CountingView()
    middleware = IdempotencyMiddleware(view)
    key = _key()
    middleware(_post(_token(), key))
    other = middleware(_post(_token(), key))
    assert view.calls == 2
    assert not other.has_header("Idempotent-Replayed")


@override_settings(**AUTH)
def test_server_error_releases_the_key():
    view = CountingView(status=503)
    middleware = IdempotencyMiddleware(view)
    token, key = _token(), _key()
    middleware(_post(token, key))
    middleware(_post(token, key))
    assert view.calls == 2


@override_settings(**AUTH)
def test_in_flight_duplicate_gets_409():
    token, key = _token(), _key()
    results = []

    def view(request):
        # A duplicate arrives while the first is still running.
        results.append(IdempotencyMiddleware(CountingView())(_post(token, key)))
        return JsonResponse({}, status=200)

    IdempotencyMiddleware(view)(_post(token, key))
    assert results[0].status_code == 409
    assert json.loads(results[0].content)["code"] == "idempotency_in_progress"


@override_settings(**AUTH)
def test_requests_without_header_or_token_pass_through():
    view = CountingView()
    middleware = IdempotencyMiddleware(view)
    plain = RequestFactory().post(OFFER, data=b"{}", content_type="application/json")
    middleware(plain)
    middleware(plain)
    middleware(_post("not-a-jwt", _key()))
    assert view.calls == 3


@override_settings(**AUTH)
def test_malformed_key_is_a_400():
    response = IdempotencyMiddleware(CountingView())(_post(_token(), "short"))
    assert response.status_code == 400


@override_settings(**AUTH)
def test_redis_down_falls_back_to_processing(monkeypatch):
    def broken():
        raise ConnectionError("down")

    monkeypatch.setattr(redis_sync, "client", broken)
    view = CountingView()
    middleware = IdempotencyMiddleware(view)
    token, key = _token(), _key()
    middleware(_post(token, key))
    middleware(_post(token, key))
    assert view.calls == 2
