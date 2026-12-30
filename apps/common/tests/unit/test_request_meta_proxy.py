"""The caller's address behind a proxy: only what our own proxies wrote counts."""

import pytest
from django.test import RequestFactory

from apps.common.request_meta import request_meta

pytestmark = pytest.mark.unit

PROXY = "10.0.0.5"


def _ip(forwarded: str | None = None) -> str | None:
    headers = {} if forwarded is None else {"HTTP_X_FORWARDED_FOR": forwarded}
    return request_meta(RequestFactory().get("/", REMOTE_ADDR=PROXY, **headers)).ip


def test_by_default_forwarded_headers_are_ignored(settings):
    settings.TRUSTED_PROXY_COUNT = 0
    assert _ip("203.0.113.9") == PROXY


def test_one_proxy_uses_the_address_it_added(settings):
    settings.TRUSTED_PROXY_COUNT = 1
    assert _ip("203.0.113.9") == "203.0.113.9"


def test_an_address_the_client_made_up_is_never_used(settings):
    settings.TRUSTED_PROXY_COUNT = 1
    assert _ip("1.1.1.1, 203.0.113.9") == "203.0.113.9"


def test_two_proxies_skip_the_inner_one(settings):
    settings.TRUSTED_PROXY_COUNT = 2
    assert _ip("1.1.1.1, 203.0.113.9, 10.0.0.4") == "203.0.113.9"


@pytest.mark.parametrize("forwarded", [None, "", "not-an-address", "203.0.113.9"])
def test_a_missing_short_or_bad_header_falls_back_to_the_connection(
    settings, forwarded
):
    settings.TRUSTED_PROXY_COUNT = 2
    assert _ip(forwarded) == PROXY


@pytest.mark.parametrize(
    ("forwarded", "expected"),
    [
        ("203.0.113.9:51234", "203.0.113.9"),
        ("2001:db8::1", "2001:db8::1"),
        ("[2001:db8::1]:443", "2001:db8::1"),
    ],
)
def test_ports_and_brackets_are_removed(settings, forwarded, expected):
    settings.TRUSTED_PROXY_COUNT = 1
    assert _ip(forwarded) == expected


def test_no_request_has_no_address():
    assert request_meta(None).ip is None
