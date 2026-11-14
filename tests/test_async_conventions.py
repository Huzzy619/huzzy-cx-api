"""Each rule in scripts/check_async_conventions.py fires on a known violation."""

from __future__ import annotations

import pytest

from scripts.check_async_conventions import check_source

pytestmark = pytest.mark.unit


def _rules(rel: str, source: str) -> list[str]:
    return [
        error.split("[", 1)[1].split("]", 1)[0] for error in check_source(rel, source)
    ]


def test_sync_ninja_handler_is_rejected():
    source = '@router.get("/x")\ndef handler(request):\n    return {}\n'
    assert _rules("apps/demo/views.py", source) == ["sync-handler"]


def test_async_ninja_handler_passes():
    source = '@router.get("/x")\nasync def handler(request):\n    return {}\n'
    assert _rules("apps/demo/views.py", source) == []


@pytest.mark.parametrize(
    "body",
    [
        "    with transaction.atomic():\n        pass\n",
        "    transaction.on_commit(lambda: None)\n",
    ],
)
def test_transaction_inside_async_def_is_rejected(body):
    source = f"async def service():\n{body}"
    assert _rules("apps/demo/services.py", source) == ["atomic-in-async"]


def test_atomic_decorator_on_async_def_is_rejected():
    source = "@transaction.atomic\nasync def service():\n    pass\n"
    assert _rules("apps/demo/services.py", source) == ["atomic-in-async"]


def test_transaction_in_nested_sync_core_passes():
    source = (
        "async def service():\n"
        "    def core():\n"
        "        with transaction.atomic():\n"
        "            pass\n"
    )
    assert _rules("apps/demo/services.py", source) == []


def test_unlisted_sync_to_async_is_rejected():
    source = "async def service():\n    await sync_to_async(load_rows)()\n"
    assert _rules("apps/demo/services.py", source) == ["sync-to-async"]


def test_allowlist_is_scoped_to_the_wrapped_callable():
    rel = "apps/interactions/services/artifacts.py"
    allowed = "async def f():\n    await sync_to_async(_presign)()\n"
    new_use = "async def f():\n    await sync_to_async(load_rows)()\n"
    assert _rules(rel, allowed) == []
    assert _rules(rel, new_use) == ["sync-to-async"]


@pytest.mark.parametrize("call", ["httpx.post(url)", "time.sleep(1)", "httpx.Client()"])
def test_blocking_call_in_async_def_is_rejected(call):
    source = f"async def service():\n    {call}\n"
    assert _rules("apps/demo/services.py", source) == ["blocking-in-async"]


def test_blocking_call_in_sync_def_passes():
    source = "def task():\n    httpx.post(url)\n    time.sleep(1)\n"
    assert _rules("workers/demo_tasks.py", source) == []


def test_django_test_client_in_tests_is_rejected():
    source = "from django.test import Client\n"
    assert _rules("apps/demo/tests/test_views.py", source) == ["test-client"]
    assert _rules("tests/test_dcr_panels.py", source) == []
