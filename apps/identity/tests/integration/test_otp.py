"""One-time codes: hashing, TTL, attempt limit, single use, supersede, throttling."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.db import connections
from django.test import override_settings
from django.utils import timezone

from apps.common.exceptions import RateLimitedError, ValidationError
from apps.identity.models import OneTimeCode
from apps.identity.services import otp
from testkit import factories

pytestmark = pytest.mark.integration

PURPOSE = OneTimeCode.Purpose.RESET_PASSWORD


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def user(db):
    return factories.UserFactory()


async def test_code_is_stored_hashed(user):
    issued = await otp.issue_otp(user, PURPOSE, "email", with_link_token=True)
    record = issued.record
    assert len(issued.code) == 6 and issued.code.isdigit()
    assert issued.code not in record.code_hash
    assert issued.token and issued.token not in record.token_hash
    assert record.status == OneTimeCode.Status.PENDING
    assert record.expires_at - timezone.now() <= timedelta(seconds=600)


async def test_code_is_single_use(user):
    issued = await otp.issue_otp(user, PURPOSE, "email")
    consumed = await otp.verify_otp(user, PURPOSE, issued.code)
    assert consumed.status == OneTimeCode.Status.CONSUMED
    with pytest.raises(ValidationError):
        await otp.verify_otp(user, PURPOSE, issued.code)


async def test_expired_code_is_rejected(user):
    issued = await otp.issue_otp(user, PURPOSE, "email")
    await OneTimeCode.objects.filter(pk=issued.record.pk).aupdate(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    with pytest.raises(ValidationError):
        await otp.verify_otp(user, PURPOSE, issued.code)
    await issued.record.arefresh_from_db()
    assert issued.record.status == OneTimeCode.Status.EXPIRED


@override_settings(OTP_MAX_ATTEMPTS=5)
async def test_code_locks_after_max_attempts(user):
    issued = await otp.issue_otp(user, PURPOSE, "email")
    wrong = "000000" if issued.code != "000000" else "111111"
    for _ in range(5):
        with pytest.raises(ValidationError):
            await otp.verify_otp(user, PURPOSE, wrong)
    await issued.record.arefresh_from_db()
    assert issued.record.status == OneTimeCode.Status.LOCKED
    assert issued.record.attempts == 5
    with pytest.raises(ValidationError):
        await otp.verify_otp(user, PURPOSE, issued.code)


@override_settings(OTP_RESEND_COOLDOWN_SECONDS=0)
async def test_new_code_supersedes_the_old_one(user):
    first = await otp.issue_otp(user, PURPOSE, "email")
    second = await otp.issue_otp(user, PURPOSE, "email")
    await first.record.arefresh_from_db()
    assert first.record.status == OneTimeCode.Status.SUPERSEDED
    if first.code != second.code:
        with pytest.raises(ValidationError):
            await otp.verify_otp(user, PURPOSE, first.code)
    assert (await otp.verify_otp(user, PURPOSE, second.code)).pk == second.record.pk


async def test_resend_cooldown(user):
    await otp.issue_otp(user, PURPOSE, "email")
    with pytest.raises(RateLimitedError):
        await otp.issue_otp(user, PURPOSE, "email")


@override_settings(OTP_RESEND_COOLDOWN_SECONDS=0, OTP_REQUEST_LIMIT=3)
async def test_issue_is_throttled_per_user(user):
    for _ in range(3):
        await otp.issue_otp(user, PURPOSE, "email")
    with pytest.raises(RateLimitedError):
        await otp.issue_otp(user, PURPOSE, "email")


@override_settings(OTP_RESEND_COOLDOWN_SECONDS=0, OTP_REQUEST_LIMIT=2)
async def test_issue_is_throttled_per_ip(db):
    for _ in range(8):
        someone = await factories.UserFactory.create()
        await otp.issue_otp(someone, PURPOSE, "email", ip="203.0.113.9")
    someone = await factories.UserFactory.create()
    with pytest.raises(RateLimitedError):
        await otp.issue_otp(someone, PURPOSE, "email", ip="203.0.113.9")


async def test_link_token_is_single_use(user):
    issued = await otp.issue_otp(user, PURPOSE, "email", with_link_token=True)
    record = await otp.verify_link_token(issued.token, PURPOSE)
    assert record.user_id == user.id
    with pytest.raises(ValidationError):
        await otp.verify_link_token(issued.token, PURPOSE)
    with pytest.raises(ValidationError):
        await otp.verify_link_token("", PURPOSE)


async def test_codes_are_scoped_to_user_and_purpose(user):
    other = await factories.UserFactory.create()
    issued = await otp.issue_otp(user, PURPOSE, "email")
    with pytest.raises(ValidationError):
        await otp.verify_otp(other, PURPOSE, issued.code)
    with pytest.raises(ValidationError):
        await otp.verify_otp(user, OneTimeCode.Purpose.VERIFY_EMAIL, issued.code)


async def test_store_code_rolls_back_when_the_insert_fails(user):
    first = await otp.issue_otp(user, PURPOSE, "email")
    # The supersede update runs first; the out-of-range expiry then fails.
    with pytest.raises(OverflowError):
        await otp._store_code(
            user=user,
            purpose=PURPOSE,
            channel="email",
            code_hash="x",
            token_hash="",
            destination="",
            ttl=-(10**12),
            ip=None,
        )
    await first.record.arefresh_from_db()
    assert first.record.status == OneTimeCode.Status.PENDING


@pytest.mark.django_db(transaction=True)
def test_concurrent_verifications_consume_the_code_once():
    user = factories.UserFactory()
    issued = async_to_sync(otp.issue_otp)(user, PURPOSE, "email")
    barrier = threading.Barrier(2)

    def attempt() -> bool:
        barrier.wait()
        try:
            async_to_sync(otp.verify_otp)(user, PURPOSE, issued.code)
            return True
        except ValidationError:
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))

    assert sorted(results) == [False, True]
    record = OneTimeCode.objects.get(pk=issued.record.pk)
    assert record.status == OneTimeCode.Status.CONSUMED


def test_masking():
    assert otp.mask_email("ada@northstar.ng") == "ad•@northstar.ng"
    assert otp.mask_phone("+2348012345678") == "+234••••••••78"
