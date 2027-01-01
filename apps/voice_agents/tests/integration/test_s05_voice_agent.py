"""S05: tool unlock, DTMF, Jev fail-open, and the published version pin."""

from pathlib import Path

import pytest
from django.test import override_settings

from apps.ai_core.decisions import decide_choice, decide_escalation
from apps.common.outbox import OutboxEvent
from apps.interactions.models import Interaction
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.facade import (
    end_voice_session,
    initialize_voice_session,
    publish_voice_agent_version,
)
from apps.voice_agents.services.tools.policy import split_tool_allowlist
from testkit import factories
from voice_worker.call.dtmf import DtmfBuffer
from voice_worker.call.triage import apply_handoff_decision

pytestmark = pytest.mark.integration

_ALLOWLIST = [
    "search_approved_knowledge",
    "verify_caller_identity",
    "get_support_case",
    "request_human_handoff",
    "end_interaction",
]


class _ChoiceAnswer:
    def __init__(self, choice: str, confidence: float) -> None:
        self.choice = choice
        self.confidence = confidence


class _NoulAnswer:
    def __init__(self, noul: float) -> None:
        self.noul = noul


class _ScoreAnswer:
    def __init__(self, score: float, confidence: float) -> None:
        self.score = score
        self.confidence = confidence


class _Response:
    def __init__(self, answers: dict) -> None:
        self.answers = answers


class _Client:
    def __init__(
        self,
        choice: str,
        confidence: float,
        *,
        nouls: dict[str, float] | None = None,
        scores: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        self._choice = choice
        self._confidence = confidence
        self._nouls = nouls or {}
        self._scores = scores or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def system_one(self, **kwargs):
        questions = kwargs.get("questions") or {}
        answers: dict = {}
        for qid in questions:
            if qid == "route" or qid == "digital_route":
                answers[qid] = _ChoiceAnswer(self._choice, self._confidence)
            elif qid in self._scores:
                score, conf = self._scores[qid]
                answers[qid] = _ScoreAnswer(score, conf)
            elif qid in self._nouls:
                answers[qid] = _NoulAnswer(self._nouls[qid])
            else:
                # Default Noul stay low; Choice confidence drives handoff in
                # the classic tests unless a test injects explicit nouls.
                answers[qid] = _NoulAnswer(0.05)

        return _Response(answers)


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
    assert "get_support_case" not in unverified
    assert "verify_caller_identity" in unverified
    assert verified == _ALLOWLIST


# Unlocking tools after verification: voice_worker/tests/agent/test_call_scope.py.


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
        "handoff",
        "interrupt",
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
        if ".venv" not in path.parts
        and "langgraph" in path.read_text(encoding="utf-8").lower()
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
    from apps.voice_agents.services.handoff.triage import triage_voice_turn

    with override_settings(JEV_ENABLED=False, TYPESAFE_API_KEY=""):
        result = await triage_voice_turn(
            session=voice_session, transcript="What is my balance?"
        )

    await voice_session.arefresh_from_db()
    assert result["route"] == "continue"
    assert voice_session.decision_trace[-1]["source"] == "disabled"
    assert voice_session.decision_trace[-1]["node"] == "route"

    # Timed, so the conversation timeline can place each check.
    from datetime import datetime

    assert datetime.fromisoformat(voice_session.decision_trace[-1]["at"])


@override_settings(
    JEV_ENABLED=True,
    TYPESAFE_API_KEY="present",
    JEV_CONFIDENCE_THRESHOLD=0.7,
)
async def test_escalation_noul_trigger_can_handoff_without_choice(monkeypatch):
    monkeypatch.setattr(
        "apps.ai_core.decisions.get_jev_client",
        lambda: _Client(
            "continue",
            0.9,
            nouls={"payment_dispute_raised": 0.92},
        ),
    )

    decision = await decide_escalation(
        transcript="This charge is wrong and I dispute it",
        trigger_conditions={
            "customer_asks_for_human": False,
            "payment_dispute_raised": True,
        },
    )

    assert decision.route == "handoff"
    assert decision.source == "jev"
    assert decision.signals["payment_dispute_raised"] >= 0.9


@override_settings(
    JEV_ENABLED=True,
    TYPESAFE_API_KEY="present",
    JEV_CONFIDENCE_THRESHOLD=0.7,
)
async def test_escalation_disabled_is_continue(monkeypatch):
    monkeypatch.setattr(
        "apps.ai_core.decisions.get_jev_client",
        lambda: _Client("handoff", 0.99),
    )
    decision = await decide_escalation(
        transcript="Get me a person",
        enable_escalation=False,
    )
    assert decision.route == "continue"
    assert decision.source == "disabled"


@override_settings(
    JEV_ENABLED=True,
    TYPESAFE_API_KEY="present",
    JEV_CONFIDENCE_THRESHOLD=0.7,
)
async def test_frustration_score_can_handoff(monkeypatch):
    monkeypatch.setattr(
        "apps.ai_core.decisions.get_jev_client",
        lambda: _Client(
            "continue",
            0.8,
            scores={"anger_or_frustration_detected": (2.0, 0.88)},
        ),
    )

    decision = await decide_escalation(
        transcript="This is ridiculous, I am furious",
        trigger_conditions={"anger_or_frustration_detected": True},
    )
    assert decision.route == "handoff"
    assert decision.signals["anger_or_frustration_detected"] >= 1.5


async def test_the_latest_check_records_whether_its_handoff_found_a_person(
    voice_session,
):
    from apps.voice_agents.services.handoff.triage import record_handoff_outcome

    voice_session.decision_trace = [{"route": "continue"}, {"route": "handoff"}]
    await voice_session.asave(update_fields=["decision_trace"])
    await record_handoff_outcome(session_id=voice_session.pk, status="OVERFLOW")
    await voice_session.arefresh_from_db()
    assert voice_session.decision_trace[-1]["outcome"] == "OVERFLOW"

    voice_session.decision_trace = [{"route": "handoff"}, {"route": "continue"}]
    await voice_session.asave(update_fields=["decision_trace"])
    await record_handoff_outcome(session_id=voice_session.pk, status="OVERFLOW")
    await voice_session.arefresh_from_db()
    assert all("outcome" not in step for step in voice_session.decision_trace)
