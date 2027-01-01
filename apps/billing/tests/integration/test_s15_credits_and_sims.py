"""S15 credit wallet, chat test and publish checklist."""

from unittest.mock import AsyncMock, patch

import pytest

from apps.billing.models import CreditLedgerEntry, OrgCreditWallet
from apps.billing.services.wallet.credits import (
    hold_credits,
    release_hold,
    settle_hold,
    top_up_credits,
)
from apps.common.exceptions import (
    InsufficientCreditsError,
    ServiceUnavailableError,
)
from apps.voice_agents.services.sessions.facade import create_voice_agent_version
from apps.voice_agents.services.studio.checklist import evaluate_publish_checklist
from apps.voice_agents.services.testing.chat_test import run_chat_test
from testkit import factories

pytestmark = pytest.mark.integration


@pytest.fixture
def agent_with_draft(db, organisation, contact_centre):
    agent = factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre, name="Sim Agent"
    )
    version = create_voice_agent_version.sync(
        voice_agent=agent,
        config={
            "greeting": "Hello there.",
            "language": "en",
            "locale": "en-NG",
            "model": "gpt-6-sol",
            "system_prompt": "Be helpful.",
            "voice": "alloy",
            "tools": ["request_human_handoff", "end_interaction"],
        },
    )
    return agent, version


async def test_top_up_and_hold_credits(db, organisation):
    wallet = await top_up_credits(
        organisation=organisation,
        amount=100,
        idempotency_key="grant-1",
    )

    assert wallet.balance == 100

    hold = await hold_credits(
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_HOLD,
        organisation=organisation,
        amount=25,
        idempotency_key="hold-1",
        ref_type="cloud_simulation_run",
        ref_id="run-1",
    )

    assert hold.delta == -25
    await wallet.arefresh_from_db()
    assert wallet.balance == 75

    again = await hold_credits(
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_HOLD,
        organisation=organisation,
        amount=25,
        idempotency_key="hold-1",
        ref_type="cloud_simulation_run",
        ref_id="run-1",
    )

    assert again.id == hold.id
    await wallet.arefresh_from_db()
    assert wallet.balance == 75


async def test_insufficient_credits(db, organisation):
    with pytest.raises(InsufficientCreditsError):
        await hold_credits(
            reason=CreditLedgerEntry.Reason.CLOUD_SIM_HOLD,
            organisation=organisation,
            amount=10,
            idempotency_key="hold-empty",
            ref_type="cloud_simulation_run",
            ref_id="x",
        )


async def test_release_and_settle_are_idempotent(db, organisation):
    await top_up_credits(organisation=organisation, amount=40, idempotency_key="g")

    hold = await hold_credits(
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_HOLD,
        organisation=organisation,
        amount=30,
        idempotency_key="h",
        ref_type="cloud_simulation_run",
        ref_id="r",
    )

    released = await release_hold(
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_RELEASE,
        organisation=organisation,
        hold=hold,
        idempotency_key="h:release",
    )

    again = await release_hold(
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_RELEASE,
        organisation=organisation,
        hold=hold,
        idempotency_key="h:release",
    )

    assert again.id == released.id
    assert released.balance_after == 40

    settled = await settle_hold(
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_SETTLE,
        organisation=organisation,
        hold=hold,
        idempotency_key="h:settle",
    )

    assert settled.delta == 0
    assert settled.balance_after == 40
    wallet = await OrgCreditWallet.objects.aget(organisation=organisation)
    assert wallet.balance == 40


async def test_hold_rolls_back_the_debit_when_the_ledger_write_fails(db, organisation):
    await top_up_credits(organisation=organisation, amount=50, idempotency_key="g")

    with (
        patch.object(
            CreditLedgerEntry.objects, "create", side_effect=RuntimeError("db down")
        ),
        pytest.raises(RuntimeError),
    ):
        await hold_credits(
            reason=CreditLedgerEntry.Reason.CLOUD_SIM_HOLD,
            organisation=organisation,
            amount=20,
            idempotency_key="h",
            ref_type="cloud_simulation_run",
            ref_id="r",
        )

    wallet = await OrgCreditWallet.objects.aget(organisation=organisation)
    assert wallet.balance == 50


_MODEL = "apps.voice_agents.services.testing.chat_test._llm_reply"


async def test_chat_test_included(db, agent_with_draft):
    agent, version = agent_with_draft
    wallets = OrgCreditWallet.objects.filter(organisation=agent.organisation)
    before = await wallets.afirst()

    with patch(
        _MODEL,
        new_callable=AsyncMock,
        return_value=("Hi, how can I help?", [], "openai:gpt-6-sol"),
    ):
        result = await run_chat_test(
            voice_agent=agent,
            message="Hello",
            version_id=version.id,
        )

    assert result["reply"] == "Hi, how can I help?"
    assert "reply_source" not in result
    assert result["simulation"] is True
    assert result["messages"][-1]["role"] == "assistant"
    after = await wallets.afirst()
    assert (before.balance if before else 0) == (after.balance if after else 0)


async def test_chat_test_reports_a_model_that_does_not_answer(db, agent_with_draft):
    from apps.voice_agents.models import ChatTestThread

    agent, version = agent_with_draft

    with patch(_MODEL, new_callable=AsyncMock, return_value=(None, [], "")):
        with pytest.raises(ServiceUnavailableError, match="did not answer"):
            await run_chat_test(
                voice_agent=agent,
                message="Hello",
                thread_id="thread-down",
                version_id=version.id,
            )

    thread = await ChatTestThread.objects.filter(thread_key="thread-down").afirst()
    assert thread is None or thread.messages == []


async def test_publish_checklist_blocks_incomplete():
    result = await evaluate_publish_checklist(
        name="",
        config={"greeting": "", "model": "", "system_prompt": ""},
    )
    assert result["ready"] is False
    assert any(not item["ok"] for item in result["required"])


async def test_publish_checklist_ready(agent_with_draft):
    agent, version = agent_with_draft
    result = await evaluate_publish_checklist(name=agent.name, config=version.config)
    assert result["ready"] is True


async def test_start_session_does_not_debit(
    db, agent_with_draft, settings, monkeypatch
):
    from apps.voice_agents.services.sessions import facade as sessions
    from apps.voice_agents.services.sessions import simulation as session_simulation

    agent, version = agent_with_draft
    await top_up_credits(
        organisation=agent.organisation, amount=50, idempotency_key="grant-free"
    )

    dispatched = []

    class FakeControl:
        async def create_agent_dispatch(self, **kwargs):
            dispatched.append(kwargs)

    # Patched where it is looked up: a miss would dispatch a real agent.
    monkeypatch.setattr(session_simulation, "get_livekit_control", FakeControl)
    settings.LIVEKIT_URL = "ws://livekit.invalid"
    settings.LIVEKIT_PUBLIC_URL = "ws://127.0.0.1:7880"
    settings.LIVEKIT_API_KEY = "devkey"
    settings.LIVEKIT_API_SECRET = "secret_dev_key_koracx_32chars_min"

    wallets = OrgCreditWallet.objects.filter(organisation=agent.organisation)
    before = (await wallets.aget()).balance
    result = await sessions.start_simulation_session(
        voice_agent=agent, version_id=version.id, actor_identity="tester"
    )
    assert result.token
    assert len(dispatched) == 1
    after = (await wallets.aget()).balance
    assert after == before


async def _hold_for_call(organisation) -> CreditLedgerEntry:
    return await hold_credits(
        reason=CreditLedgerEntry.Reason.WHATSAPP_VOICE_HOLD,
        organisation=organisation,
        amount=25,
        idempotency_key="wa-hold-call",
        ref_type="whatsapp_voice_call",
        ref_id="call",
    )


async def _release(organisation, hold: CreditLedgerEntry) -> None:
    await release_hold(
        organisation=organisation,
        hold=hold,
        idempotency_key="wa-release-call",
        reason=CreditLedgerEntry.Reason.WHATSAPP_VOICE_RELEASE,
    )


async def _balance(organisation) -> int:
    return (await OrgCreditWallet.objects.aget(organisation=organisation)).balance


async def test_holding_again_after_a_release_debits_again(db, organisation):
    await top_up_credits(
        organisation=organisation, amount=100, idempotency_key="grant-1"
    )
    first = await _hold_for_call(organisation)
    await _release(organisation, first)

    second = await _hold_for_call(organisation)
    assert second.id != first.id
    assert await _balance(organisation) == 75
    # A live hold is never debited twice, and callers find it under the same key.
    assert (await _hold_for_call(organisation)).id == second.id
    assert await _balance(organisation) == 75
    live = await CreditLedgerEntry.objects.aget(idempotency_key="wa-hold-call")
    assert live.id == second.id

    # A late release of the first hold refunds nothing more.
    await _release(organisation, first)
    assert await _balance(organisation) == 75

    # The new hold can be released, once.
    await _release(organisation, second)
    await _release(organisation, second)
    assert await _balance(organisation) == 100

    third = await _hold_for_call(organisation)
    await settle_hold(
        organisation=organisation,
        hold=third,
        idempotency_key="wa-settle-call",
        reason=CreditLedgerEntry.Reason.WHATSAPP_VOICE_SETTLE,
    )

    assert (await _hold_for_call(organisation)).id == third.id
    assert await _balance(organisation) == 75


async def test_holding_again_after_a_release_needs_the_credits(db, organisation):
    await top_up_credits(organisation=organisation, amount=25, idempotency_key="g")
    hold = await _hold_for_call(organisation)
    await _release(organisation, hold)
    await OrgCreditWallet.objects.filter(organisation=organisation).aupdate(balance=0)

    with pytest.raises(InsufficientCreditsError):
        await _hold_for_call(organisation)
