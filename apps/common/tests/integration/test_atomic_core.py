"""atomic_core runs a sync unit of work in one transaction from async code."""

from __future__ import annotations

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, transaction

from apps.common.db import atomic_core
from apps.organisations.models import Organisation

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


class _Boom(Exception):
    pass


@atomic_core
def _create_two(*, slug: str, fail_midway: bool, fired: list[str]) -> Organisation:
    first = Organisation.objects.create(name="First", slug=f"{slug}-1")
    transaction.on_commit(lambda: fired.append(first.slug))
    if fail_midway:
        raise _Boom
    Organisation.objects.create(name="Second", slug=f"{slug}-2")
    return first


@atomic_core
def _in_atomic_block() -> bool:
    return connection.in_atomic_block


async def test_core_runs_inside_a_transaction():
    assert await _in_atomic_block() is True


# The capture context manager must be entered on the main thread, where the
# thread-sensitive core runs, so these two tests drive the core via
# async_to_sync instead of being ``async def``.


def test_failure_midway_rolls_back_everything(db, django_capture_on_commit_callbacks):
    fired: list[str] = []

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with pytest.raises(_Boom):
            async_to_sync(_create_two)(slug="rollback", fail_midway=True, fired=fired)

    assert not Organisation.objects.filter(slug__startswith="rollback").exists()
    assert callbacks == []
    assert fired == []


def test_on_commit_fires_only_after_commit(db, django_capture_on_commit_callbacks):
    fired: list[str] = []

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        created = async_to_sync(_create_two)(
            slug="commit", fail_midway=False, fired=fired
        )
        assert fired == []

    assert len(callbacks) == 1
    callbacks[0]()
    assert fired == [created.slug]
    assert Organisation.objects.filter(slug__startswith="commit").count() == 2


def test_sync_attribute_composes_inside_another_transaction(db):
    with transaction.atomic():
        assert _in_atomic_block.sync() is True


@pytest.mark.django_db(transaction=True)
async def test_real_commit_and_rollback_with_transaction_db():
    fired: list[str] = []

    with pytest.raises(_Boom):
        await _create_two(slug="tx-rollback", fail_midway=True, fired=fired)
    assert fired == []
    assert not await Organisation.objects.filter(
        slug__startswith="tx-rollback"
    ).aexists()

    await _create_two(slug="tx-commit", fail_midway=False, fired=fired)
    assert fired == ["tx-commit-1"]
    assert await Organisation.objects.filter(slug__startswith="tx-commit").acount() == 2
