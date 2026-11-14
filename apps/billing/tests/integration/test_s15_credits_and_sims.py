"""S15 credits gate, chat test, checklist, mocked Cloud runs."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from apps.billing.models import CreditLedgerEntry, OrgCreditWallet
from apps.billing.services.credits import (
    credits_snapshot,
    hold_credits,
    release_hold,
    settle_hold,
    top_up_credits,
)
from apps.common.exceptions import InsufficientCreditsError, ValidationError
from apps.voice_agents.livekit_cloud import (
    MockCloudSimulationsClient,
    set_cloud_simulations_client,
)
from apps.voice_agents.services.chat_test import run_chat_test
from apps.voice_agents.services.checklist import evaluate_publish_checklist
from apps.voice_agents.services.cloud_simulations import start_cloud_simulation_run
from apps.voice_agents.services.sessions import create_voice_agent_version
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
            "language": "en-NG",
            "model": "gpt-4o-mini",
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
            organisation=organisation,
            amount=10,
            idempotency_key="hold-empty",
            ref_type="cloud_simulation_run",
            ref_id="x",
        )


async def test_release_and_settle_are_idempotent(db, organisation):
    await top_up_credits(organisation=organisation, amount=40, idempotency_key="g")
    hold = await hold_credits(
        organisation=organisation,
        amount=30,
        idempotency_key="h",
        ref_type="cloud_simulation_run",
        ref_id="r",
    )
    released = await release_hold(
        organisation=organisation, hold=hold, idempotency_key="h:release"
    )
    again = await release_hold(
        organisation=organisation, hold=hold, idempotency_key="h:release"
    )
    assert again.id == released.id
    assert released.balance_after == 40
    settled = await settle_hold(
        organisation=organisation, hold=hold, idempotency_key="h:settle"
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
            organisation=organisation,
            amount=20,
            idempotency_key="h",
            ref_type="cloud_simulation_run",
            ref_id="r",
        )
    wallet = await OrgCreditWallet.objects.aget(organisation=organisation)
    assert wallet.balance == 50


async def test_chat_test_included(db, agent_with_draft):
    agent, version = agent_with_draft
    wallets = OrgCreditWallet.objects.filter(organisation=agent.organisation)
    before = await wallets.afirst()
    result = await run_chat_test(
        voice_agent=agent,
        message="Hello",
        version_id=version.id,
    )
    assert result["reply"]
    assert result["simulation"] is True
    assert result["messages"][-1]["role"] == "assistant"
    after = await wallets.afirst()
    assert (before.balance if before else 0) == (after.balance if after else 0)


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


async def test_cloud_run_requires_platform(db, agent_with_draft, settings):
    settings.CLOUD_SIMULATIONS_PLATFORM_ENABLED = False
    agent, version = agent_with_draft
    with pytest.raises(ValidationError, match="not enabled on this platform"):
        await start_cloud_simulation_run(
            voice_agent=agent,
            version_id=version.id,
            scenario_group_id=None,
            mode="text",
            idempotency_key="cloud-1",
        )


async def test_cloud_run_holds_and_settles(db, agent_with_draft, settings):
    settings.CLOUD_SIMULATIONS_PLATFORM_ENABLED = True
    agent, version = agent_with_draft
    org = agent.organisation
    org.metadata = {
        **(org.metadata or {}),
        "cloud_simulations": {"enabled": True, "credits_per_text_run": 25},
    }
    await org.asave(update_fields=["metadata", "updated_at"])
    await top_up_credits(organisation=org, amount=100, idempotency_key="grant-cloud")
    set_cloud_simulations_client(MockCloudSimulationsClient())
    try:
        run = await start_cloud_simulation_run(
            voice_agent=agent,
            version_id=version.id,
            scenario_group_id=None,
            mode="text",
            idempotency_key="cloud-ok",
        )
        assert run.status == "completed"
        assert run.credits_settled is True
        assert run.credits_held == 25
        wallet = await OrgCreditWallet.objects.aget(organisation=org)
        assert wallet.balance == 75
        assert await CreditLedgerEntry.objects.filter(
            organisation=org, reason=CreditLedgerEntry.Reason.CLOUD_SIM_HOLD
        ).aexists()
        snap = await credits_snapshot(organisation=org)
        assert snap["cloud_simulations"]["enabled"] is True
    finally:
        set_cloud_simulations_client(None)


async def test_start_session_does_not_debit(
    db, agent_with_draft, settings, monkeypatch
):
    from apps.voice_agents.services import sessions

    agent, version = agent_with_draft
    await top_up_credits(
        organisation=agent.organisation, amount=50, idempotency_key="grant-free"
    )

    class FakeControl:
        async def create_agent_dispatch(self, **kwargs):
            return None

    monkeypatch.setattr(sessions, "get_livekit_control", lambda: FakeControl())
    settings.LIVEKIT_PUBLIC_URL = "ws://127.0.0.1:7880"
    settings.LIVEKIT_API_KEY = "devkey"
    settings.LIVEKIT_API_SECRET = "secret_dev_key_koracx_32chars_min"

    wallets = OrgCreditWallet.objects.filter(organisation=agent.organisation)
    before = (await wallets.aget()).balance
    result = await sessions.start_simulation_session(
        voice_agent=agent, version_id=version.id, actor_identity="tester"
    )
    assert result.token
    after = (await wallets.aget()).balance
    assert after == before
