"""S05: tool unlock, DTMF, Jev fail-open, and the published version pin."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from django.test import override_settings

from apps.ai_core.decisions import decide_choice
from apps.common.outbox import OutboxEvent
from apps.interactions.models import Interaction
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions import (
    end_voice_session,
    initialize_voice_session,
    publish_voice_agent_version,
)
from apps.voice_agents.services.tool_policy import split_tool_allowlist
from testkit import factories

_WORKER_SRC = Path(__file__).resolve().parents[4] / "voice_worker" / "src"
if str(_WORKER_SRC) not in sys.path:
    sys.path.insert(0, str(_WORKER_SRC))

from voice_worker.dtmf import DtmfBuffer  # noqa: E402
from voice_worker.triage import apply_handoff_decision  # noqa: E402
from voice_worker.verification import unlock_verified_tools  # noqa: E402

pytestmark = pytest.mark.integration

_ALLOWLIST = [
    "search_approved_knowledge",
    "verify_caller_identity",
    "get_transaction_status",
    "get_support_case",
    "request_human_handoff",
    "end_interaction",
]


class _Answer:
    def __init__(self, choice: str, confidence: float) -> None:
        self.choice = choice
        self.confidence = confidence


class _Response:
    def __init__(self, choice: str, confidence: float) -> None:
        self.answers = {"route": _Answer(choice, confidence)}


class _Client:
    def __init__(self, choice: str, confidence: float) -> None:
        self._choice = choice
        self._confidence = confidence

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def system_one(self, **kwargs):
        return _Response(self._choice, self._confidence)


class _Agent:
    def __init__(self) -> None:
        self.tools: list[str] = ["verify_caller_identity"]

    async def update_tools(self, tools: list[str]) -> None:
        self.tools = tools


def _calls():
    seen: list[str] = []

    def interrupt() -> None:
        seen.append("interrupt")

    async def speak(text: str) -> None:
        seen.append(text)

    async def handoff() -> None:
        seen.append("handoff")

    return seen, interrupt, speak, handoff


def test_unverified_allowlist_omits_protected_tools():
    unverified, verified = split_tool_allowlist(_ALLOWLIST)
    assert "get_transaction_status" not in unverified
    assert "get_support_case" not in unverified
    assert "verify_caller_identity" in unverified
    assert verified == _ALLOWLIST


async def test_verified_result_replaces_the_tool_list():
    agent = _Agent()
    tools = ["verify_caller_identity", "get_transaction_status"]
    unlocked = await unlock_verified_tools(agent, tools)
    assert unlocked is True
    assert agent.tools == tools


def test_dtmf_submits_four_digits_or_a_hash():
    four = DtmfBuffer()
    assert four.push("1") is None
    assert four.push("2") is None
    assert four.push("3") is None
    assert four.push("4") == "1234"
    assert four.digits == ""

    hashed = DtmfBuffer()
    assert hashed.push("9") is None
    assert hashed.push("8") is None
    assert hashed.push("#") == "98"
    assert hashed.digits == ""


@override_settings(JEV_ENABLED=False, TYPESAFE_API_KEY="present")
async def test_disabled_jev_is_a_miss_and_does_not_interrupt():
    decision = await decide_choice(transcript="I want a person")
    seen, interrupt, speak, handoff = _calls()
    applied = await apply_handoff_decision(
        route=decision.route,
        confidence=decision.confidence,
        interrupt=interrupt,
        speak=speak,
        handoff=handoff,
    )
    assert decision.source == "disabled"
    assert decision.route == "continue"
    assert applied is False
    assert seen == []


@override_settings(
    JEV_ENABLED=True,
    TYPESAFE_API_KEY="present",
    JEV_CONFIDENCE_THRESHOLD=0.7,
)
async def test_classifier_exception_is_a_miss_and_does_not_interrupt(monkeypatch):
    def explode():
        raise RuntimeError("classifier down")

    monkeypatch.setattr("apps.ai_core.decisions.get_jev_client", explode)
    decision = await decide_choice(transcript="hello")
    seen, interrupt, speak, handoff = _calls()
    applied = await apply_handoff_decision(
        route=decision.route,
        confidence=decision.confidence,
        interrupt=interrupt,
        speak=speak,
        handoff=handoff,
    )
    assert decision.source == "jev_miss"
    assert decision.trace["node"] == "route"
    assert applied is False
    assert seen == []


@override_settings(
    JEV_ENABLED=True,
    TYPESAFE_API_KEY="present",
    JEV_CONFIDENCE_THRESHOLD=0.7,
)
async def test_high_confidence_handoff_interrupts_once(monkeypatch):
    monkeypatch.setattr(
        "apps.ai_core.decisions.get_jev_client",
        lambda: _Client("handoff", 0.91),
    )
    decision = await decide_choice(transcript="Please get me an agent")
    seen, interrupt, speak, handoff = _calls()
    applied = await apply_handoff_decision(
        route=decision.route,
        confidence=decision.confidence,
        interrupt=interrupt,
        speak=speak,
        handoff=handoff,
    )
    assert decision.source == "jev"
    assert decision.route == "handoff"
    assert applied is True
    assert seen == [
        "interrupt",
        "handoff",
        "I'll connect you with a colleague now.",
    ]
    assert seen.count("handoff") == 1
    assert seen.count("interrupt") == 1


@override_settings(
    JEV_ENABLED=True,
    TYPESAFE_API_KEY="present",
    JEV_CONFIDENCE_THRESHOLD=0.7,
)
async def test_low_confidence_handoff_is_a_miss(monkeypatch):
    monkeypatch.setattr(
        "apps.ai_core.decisions.get_jev_client",
        lambda: _Client("handoff", 0.4),
    )
    decision = await decide_choice(transcript="maybe a person")
    seen, interrupt, speak, handoff = _calls()
    applied = await apply_handoff_decision(
        route=decision.route,
        confidence=decision.confidence,
        interrupt=interrupt,
        speak=speak,
        handoff=handoff,
    )
    assert decision.source == "jev_low_confidence"
    assert decision.route == "continue"
    assert applied is False
    assert seen == []


def test_voice_worker_has_no_langgraph_import():
    root = Path(__file__).resolve().parents[4] / "voice_worker"
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "langgraph" in path.read_text(encoding="utf-8").lower()
    ]
    assert offenders == []


@pytest.fixture
def published_agent(db, organisation, contact_centre):
    agent = factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre
    )
    version = factories.VoiceAgentVersionFactory(voice_agent=agent, version=1)
    publish_voice_agent_version.sync(version=version)
    agent.refresh_from_db()
    return agent


async def test_initialize_keeps_the_version_used_at_start(
    db, published_agent, channel_connection
):
    started = await initialize_voice_session(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="provider-call-s05-pin",
        room_name="room-s05-pin",
    )
    pinned = started.voice_agent_version_id
    later = await factories.VoiceAgentVersionFactory.create(
        voice_agent=published_agent, version=2
    )
    await publish_voice_agent_version(version=later)
    await published_agent.arefresh_from_db()
    assert published_agent.active_version_id == later.id

    again = await initialize_voice_session(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="provider-call-s05-pin",
        room_name="room-s05-pin",
    )
    assert again.id == started.id
    assert again.voice_agent_version_id == pinned
    assert again.voice_agent_version_id != later.id


async def test_hangup_completes_the_interaction(voice_session):
    ended = await end_voice_session(session=voice_session, reason="completed")
    await voice_session.interaction.arefresh_from_db()
    assert ended.status == VoiceSession.Status.ENDED
    assert voice_session.interaction.status == Interaction.Status.COMPLETED
    assert await OutboxEvent.objects.filter(
        event_type="interaction.completed",
        aggregate_id=voice_session.interaction_id,
    ).aexists()


async def test_triage_appends_a_decision_trace(voice_session):
    from apps.voice_agents.services.triage import triage_voice_turn

    with override_settings(JEV_ENABLED=False, TYPESAFE_API_KEY=""):
        result = await triage_voice_turn(
            session=voice_session, transcript="What is my balance?"
        )
    await voice_session.arefresh_from_db()
    assert result["route"] == "continue"
    assert voice_session.decision_trace[-1]["source"] == "disabled"
    assert voice_session.decision_trace[-1]["node"] == "route"
