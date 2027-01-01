"""Businesses choose how customers' identity is checked, or that it isn't."""

import re
from unittest.mock import AsyncMock, patch

import pytest
from django.test import override_settings

from apps.connections.models import CrmConnection, CrmPerson
from apps.customers.models import Customer, CustomerIdentifier, IdentityCheck
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.facade import (
    initialize_voice_session,
    publish_voice_agent_version,
)
from apps.voice_agents.services.sessions.identity_methods import (
    apply_identity_choice,
    keypad_digits,
    rules_for,
)
from apps.voice_agents.services.sessions.initialisation import allowed_tools_for_session
from apps.voice_agents.tools import execute_voice_tool
from testkit import factories

pytestmark = pytest.mark.integration

PHONE = "+2348012345678"
VERIFY = "verify_caller_identity"
SMS = "apps.notifications.messaging.sms.factory.SMSProviderFactory.get_sms_provider"
CONFIG = {"tools": [VERIFY, "get_support_case"]}


@pytest.fixture
def ada(db, organisation):
    customer = Customer.objects.create(
        organisation=organisation, display_name="Ada", external_reference="AC-1042"
    )
    CustomerIdentifier.objects.create(
        organisation=organisation,
        customer=customer,
        identifier_type="phone",
        normalized_value=PHONE,
    )
    return customer


@pytest.fixture
def call(db, organisation, contact_centre, channel_connection):
    """A new call from ``number``, once the business has chosen ``method``."""

    agent = factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre
    )
    version = factories.VoiceAgentVersionFactory(voice_agent=agent, version=1)
    version.config = {**version.config, **CONFIG}
    version.save()
    publish_voice_agent_version.sync(version=version)
    calls = iter(range(100))

    async def start(method=None, number=PHONE) -> VoiceSession:
        if method:
            await IdentityCheck.objects.aupdate_or_create(
                organisation=organisation, defaults={"method": method}
            )

        name = f"call-{next(calls)}"
        session = await initialize_voice_session(
            provider_connection_id=channel_connection.provider_account_id,
            provider_call_id=name,
            room_name=name,
        )

        session.interaction.from_number = number
        await session.interaction.asave(update_fields=["from_number"])

        return await apply_identity_choice(session)

    return start


async def _check(session, factor="", key="k"):
    session = await VoiceSession.objects.select_related(
        "interaction", "organisation", "voice_agent_version", "verified_customer"
    ).aget(pk=session.pk)
    return await execute_voice_tool(
        session=session,
        tool_name=VERIFY,
        idempotency_key=f"{key}-{factor}",
        payload={"factor": factor},
    )


async def test_nobody_is_asked_unless_the_business_says_so(call, ada):
    session = await call()
    assert session.identity_method == "off"
    assert VERIFY not in allowed_tools_for_session(session)
    assert not session.knows_customer()
    assert "Never ask" in await rules_for(session, CONFIG)
    assert keypad_digits("off", allowed_tools_for_session(session)) == 0
    refused = await _check(session)
    assert refused.status == "denied"


async def test_an_agent_without_the_check_is_told_nothing_by_default(call):
    assert await rules_for(await call(), {"tools": []}) == ""


async def test_a_known_number_is_enough_when_the_business_goes_by_it(call, ada):
    session = await call("phone")
    assert session.verified_customer_id == ada.pk
    assert session.knows_customer()
    # Honest records: this is not a passed check.
    assert not session.is_verified()
    await session.interaction.arefresh_from_db()
    assert session.interaction.customer_id == ada.pk
    assert session.interaction.customer_verified is False
    assert VERIFY not in allowed_tools_for_session(session)
    assert "as Ada" in await rules_for(session, CONFIG)


async def test_an_unknown_number_stays_locked(call, ada):
    session = await call("phone", "+2348099999999")
    assert not session.knows_customer()
    assert "not in the business's records" in await rules_for(session, CONFIG)


async def test_a_number_two_people_share_is_nobodys(call, ada, organisation):
    crm = await _crm(organisation)
    for outside_id, name in (("1", "Bola"), ("2", "Chidi")):
        await _person(crm, outside_id, name)

    assert not (await call("phone")).knows_customer()


async def test_someone_only_the_crm_knows_becomes_a_customer(call, organisation):
    await _person(await _crm(organisation), "1", "Bola Ade")
    session = await call("phone")
    customer = await Customer.objects.aget(organisation=organisation)
    assert customer.display_name == "Bola Ade"
    assert session.verified_customer_id == customer.pk


async def test_a_text_message_code(call, ada):
    session = await call("code")
    assert keypad_digits("code", allowed_tools_for_session(session)) == 6
    sms = AsyncMock()
    with patch(SMS, return_value=sms):
        first = await _check(session)

    assert first.output["status"] == "code_sent"
    assert sms.send_sms_async.await_args.kwargs["to"] == PHONE
    code = re.match(r"\d{6}", sms.send_sms_async.await_args.kwargs["text"]).group()

    wrong = await _check(session, "000000" if code != "000000" else "111111")
    assert wrong.output["status"] == "failed"
    assert wrong.output["attempts_remaining"] == 2
    right = await _check(session, code)
    assert right.output["status"] == "verified"
    await session.arefresh_from_db()
    assert session.is_verified()


async def test_a_code_needs_one_to_be_sent_first(call, ada):
    result = await _check(await call("code"), "123456")
    assert result.output["status"] == "code_expired"
    assert result.output["attempts_remaining"] == 3


async def test_a_text_that_fails_is_not_the_customers_fault(call, ada):
    session = await call("code")
    sms = AsyncMock()
    sms.send_sms_async.side_effect = RuntimeError("down")
    with patch(SMS, return_value=sms):
        result = await _check(session)

    assert result.output["status"] == "unavailable"


async def test_no_code_is_sent_to_a_stranger(call, ada):
    session = await call("code", "+2348099999999")

    with patch(SMS) as sms:
        result = await _check(session)

    assert result.output["status"] == "not_recognised"
    sms.assert_not_called()


async def test_codes_to_one_number_are_limited(call, ada):
    sms = AsyncMock()
    with patch(SMS, return_value=sms):
        for turn in range(6):
            result = await _check(await call("code"), key=str(turn))

    assert result.output["status"] == "locked_out"
    assert sms.send_sms_async.await_count == 5


async def test_a_test_call_never_texts_anyone(call, ada):
    session = await call("code")
    session.interaction.is_simulation = True
    await session.interaction.asave(update_fields=["is_simulation"])

    with patch(SMS) as sms:
        first = await _check(session)

    sms.assert_not_called()
    assert "123456" in first.output["message"]
    assert (await _check(session, "123456")).output["status"] == "verified"


@pytest.mark.parametrize("said", ["AC-1042", "ac 1042", "AC1042"])
async def test_a_customer_number(call, ada, said):
    session = await call("reference")
    assert (await _check(session)).output["status"] == "number_needed"
    assert (await _check(session, said)).output["status"] == "verified"


async def test_a_wrong_customer_number_locks_after_three(call, ada):
    session = await call("reference")
    for guess in ("1", "2", "3"):
        assert (await _check(session, guess)).output["status"] == "failed"

    assert (await _check(session, "AC-1042")).output["status"] == "locked_out"


async def test_calling_back_is_not_a_way_to_keep_guessing(call, ada):
    for number in range(5):
        session = await call("reference")
        for guess in range(3):
            await _check(session, f"{number}{guess}")

    result = await _check(await call("reference"), "AC-1042")
    assert result.output["status"] == "locked_out"


async def test_a_customer_without_a_number_on_file_cannot_pass(call, ada):
    ada.external_reference = ""
    await ada.asave()
    session = await call("reference")
    assert (await _check(session, " ")).output["status"] == "not_recognised"


@override_settings(IDENTITY_VERIFICATION_DEMO_CODE="1234")
async def test_the_choice_is_fixed_for_a_conversation_that_started(call, ada):
    session = await call("code")
    await IdentityCheck.objects.aupdate(method="phone")
    await apply_identity_choice(session)
    await session.arefresh_from_db()
    assert session.identity_method == "code"
    assert not session.knows_customer()


async def _crm(organisation) -> CrmConnection:
    from django.utils import timezone

    return await CrmConnection.objects.acreate(
        organisation=organisation,
        provider="hubspot",
        account_id="1",
        log_from=timezone.now(),
    )


async def _person(crm, outside_id, name, phones=(PHONE,)) -> CrmPerson:
    return await CrmPerson.objects.acreate(
        organisation_id=crm.organisation_id,
        connection=crm,
        outside_id=outside_id,
        name=name,
        phones=list(phones),
    )
