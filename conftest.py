"""Shared pytest fixtures."""

import contextlib
import inspect

import pytest
from asgiref.sync import async_to_sync

from apps.telephony.ports import CanonicalVoiceEvent
from testkit import factories

pytest_plugins = ["testkit.network", "testkit.containers"]


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    """Run ``async def`` tests the way Django's TestCase does.

    ``async_to_sync`` from the main thread routes ``thread_sensitive`` ORM work
    back onto the main thread, so async tests share the ``django_db``
    transaction (and its rollback) with sync fixtures.
    """

    if not inspect.iscoroutinefunction(pyfuncitem.obj):
        return None

    names = pyfuncitem._fixtureinfo.argnames
    async_to_sync(pyfuncitem.obj)(**{n: pyfuncitem.funcargs[n] for n in names})

    return True


@pytest.fixture(autouse=True)
def _empty_cache_layer():
    """Each test starts with an empty read-model cache and a closed breaker."""

    import redis

    from apps.common.cache_layer import invalidation, metrics

    metrics.breaker.reset()
    yield
    metrics.breaker.reset()

    with contextlib.suppress(redis.RedisError):  # a test may point Redis elsewhere
        invalidation.purge_pattern("cache-test:*")


@pytest.fixture
def organisation(db):
    return async_to_sync(factories.OrganisationFactory.create)()


@pytest.fixture
def contact_centre(db, organisation):
    return async_to_sync(factories.ContactCentreFactory.create)(
        organisation=organisation
    )


@pytest.fixture
def channel_connection(db, organisation, contact_centre):
    return async_to_sync(factories.ChannelConnectionFactory.create)(
        organisation=organisation,
        contact_centre=contact_centre,
        provider_account_id="test-account",
    )


@pytest.fixture
def interaction(db, organisation, contact_centre, channel_connection):
    return async_to_sync(factories.InteractionFactory.create)(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
    )


@pytest.fixture
def voice_agent_version(db, organisation, contact_centre):
    voice_agent = async_to_sync(factories.VoiceAgentFactory.create)(
        organisation=organisation, contact_centre=contact_centre
    )
    return async_to_sync(factories.VoiceAgentVersionFactory.create)(
        voice_agent=voice_agent
    )


@pytest.fixture
def voice_session(db, organisation, interaction, voice_agent_version):
    return async_to_sync(factories.VoiceSessionFactory.create)(
        organisation=organisation,
        interaction=interaction,
        voice_agent_version=voice_agent_version,
    )


@pytest.fixture
def call_started_event(channel_connection):
    return CanonicalVoiceEvent(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="provider-call-1",
        provider_event_id="evt-started-1",
        event_type="call.started",
        occurred_at="2026-10-12T10:30:00Z",
        from_number="+2348011111111",
        to_number=channel_connection.inbound_number,
        raw_event={"type": "call.started"},
    )
