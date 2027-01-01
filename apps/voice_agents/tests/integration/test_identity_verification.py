"""Integration tests for the caller identity-verification workflow.

These prove the verification gate cannot be bypassed: a caller is only treated
as verified after a provider match, attempts are bounded, and verification-
required tools stay denied until then.
"""

import pytest
from django.test import override_settings

from apps.customers.models import Customer, CustomerIdentifier
from apps.voice_agents.models import IdentityVerificationAttempt, VoiceSession
from apps.voice_agents.services.sessions.facade import (
    initialize_voice_session,
    publish_voice_agent_version,
    verify_caller_identity,
)
from apps.voice_agents.tools import execute_voice_tool
from testkit import factories

pytestmark = pytest.mark.integration

DEMO_CODE = "1234"
PHONE = "+2348012345678"
VERIFY_SETTINGS = dict(
    IDENTITY_VERIFICATION_DEMO_CODE=DEMO_CODE,
    IDENTITY_VERIFICATION_MAX_ATTEMPTS=3,
)


@pytest.fixture
def published_agent(db, organisation, contact_centre):
    agent = factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre
    )
    version = factories.VoiceAgentVersionFactory(voice_agent=agent, version=1)
    publish_voice_agent_version.sync(version=version)
    agent.refresh_from_db()

    return agent


@pytest.fixture
def session_with_customer(db, published_agent, channel_connection, organisation):
    session = initialize_voice_session.sync(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="call-verify-1",
        room_name="room-verify-1",
    )

    interaction = session.interaction
    interaction.from_number = PHONE
    interaction.save(update_fields=["from_number", "updated_at"])

    customer = Customer.objects.create(organisation=organisation, display_name="Ada")
    CustomerIdentifier.objects.create(
        organisation=organisation,
        customer=customer,
        identifier_type=CustomerIdentifier.Type.PHONE,
        normalized_value=PHONE,
    )

    return session, customer


@override_settings(**VERIFY_SETTINGS)
async def test_correct_factor_verifies_and_binds_customer(session_with_customer):
    session, customer = session_with_customer
    result = await verify_caller_identity(session=session, factor=DEMO_CODE)

    assert result.status == IdentityVerificationAttempt.Status.VERIFIED
    assert result.customer == customer

    await session.arefresh_from_db()
    assert session.is_verified()
    assert session.verified_customer_id == customer.id

    assert (
        await IdentityVerificationAttempt.objects.filter(
            voice_session=session,
            status=IdentityVerificationAttempt.Status.VERIFIED,
        ).acount()
        == 1
    )


@override_settings(**VERIFY_SETTINGS)
async def test_wrong_factor_fails_and_records_attempt(session_with_customer):
    session, _ = session_with_customer
    result = await verify_caller_identity(session=session, factor="0000")

    assert result.status == IdentityVerificationAttempt.Status.FAILED
    assert result.reason == "factor_mismatch"
    assert result.attempts_remaining == 2
    await session.arefresh_from_db()
    assert session.authentication_status == VoiceSession.AuthenticationStatus.PENDING


@override_settings(**VERIFY_SETTINGS)
async def test_attempt_limit_locks_out(session_with_customer):
    session, _ = session_with_customer

    for _ in range(3):
        await verify_caller_identity(session=session, factor="0000")

    result = await verify_caller_identity(session=session, factor="0000")
    assert result.status == IdentityVerificationAttempt.Status.LOCKED_OUT
    assert result.attempts_remaining == 0

    await session.arefresh_from_db()
    assert session.authentication_status == VoiceSession.AuthenticationStatus.FAILED


@override_settings(**VERIFY_SETTINGS)
async def test_verification_required_tool_denied_until_verified(session_with_customer):
    session, _ = session_with_customer

    denied = await execute_voice_tool(
        session=session,
        tool_name="get_support_case",
        idempotency_key="idem-pre-verify",
        payload={"reference": "CASE-1"},
    )

    assert denied.status == "denied"

    await verify_caller_identity(session=session, factor=DEMO_CODE)
    await session.arefresh_from_db()

    allowed = await execute_voice_tool(
        session=session,
        tool_name="get_support_case",
        idempotency_key="idem-post-verify",
        payload={"reference": "CASE-1"},
    )

    assert allowed.status == "succeeded"


@override_settings(
    IDENTITY_VERIFICATION_DEMO_CODE="", IDENTITY_VERIFICATION_MAX_ATTEMPTS=3
)
async def test_verification_fails_closed_without_provider(session_with_customer):
    session, _ = session_with_customer
    # No code was checked, so the tries never lock the caller out.
    for _ in range(4):
        result = await verify_caller_identity(session=session, factor=DEMO_CODE)
        assert result.status == "unavailable"
        assert result.reason == "verification_unavailable"
        assert result.attempts_remaining == 3

    await session.arefresh_from_db()
    assert not session.is_verified()


@override_settings(IDENTITY_VERIFICATION_DEMO_CODE="")
async def test_unavailable_tool_result_does_not_blame_the_code(session_with_customer):
    session, _ = session_with_customer
    result = await execute_voice_tool(
        session=session,
        tool_name="verify_caller_identity",
        idempotency_key="idem-unavailable",
        payload={"factor": DEMO_CODE},
    )

    assert result.output["status"] == "unavailable"
    assert "Do not ask for the code again" in result.output["message"]


@override_settings(**VERIFY_SETTINGS)
async def test_verification_links_customer_to_interaction(session_with_customer):
    session, customer = session_with_customer
    await verify_caller_identity(session=session, factor=DEMO_CODE)

    interaction = await session.interaction.__class__.objects.aget(
        pk=session.interaction_id
    )
    assert interaction.customer_verified
    assert interaction.customer_id == customer.id


@pytest.fixture
def session_unknown_caller(db, published_agent, channel_connection):
    session = initialize_voice_session.sync(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="call-verify-unknown",
        room_name="room-verify-unknown",
    )

    interaction = session.interaction
    interaction.from_number = "simulation"
    interaction.save(update_fields=["from_number", "updated_at"])

    return session


@override_settings(**VERIFY_SETTINGS)
async def test_unknown_caller_does_not_use_up_attempts(session_unknown_caller):
    session = session_unknown_caller

    for _ in range(4):
        result = await verify_caller_identity(session=session, factor=DEMO_CODE)
        assert result.status == "not_recognised"
        assert result.reason == "customer_not_found"
        assert result.attempts_remaining == 3

    await session.arefresh_from_db()
    assert session.authentication_status == VoiceSession.AuthenticationStatus.PENDING

    # Each try is still recorded for the audit trail.
    assert (
        await IdentityVerificationAttempt.objects.filter(
            voice_session=session, failure_reason="customer_not_found"
        ).acount()
        == 4
    )


@override_settings(**VERIFY_SETTINGS)
async def test_unknown_caller_tool_result_tells_agent_not_to_retry(
    session_unknown_caller,
):
    result = await execute_voice_tool(
        session=session_unknown_caller,
        tool_name="verify_caller_identity",
        idempotency_key="idem-unknown-caller",
        payload={"factor": DEMO_CODE},
    )

    assert result.status == "succeeded"
    assert result.output["status"] == "not_recognised"
    assert result.output["attempts_remaining"] == 3
    assert "not linked to a customer" in result.output["message"]
    assert "Do not ask for the code again" in result.output["message"]
