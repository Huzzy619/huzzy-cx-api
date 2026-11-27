"""Fail-open Jev judgments for voice triage and digital routing.

Code owns thresholds, fail-open, and side effects. Jev owns semantic matches
over transcripts. The TypeSafe key stays on the API.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings

from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

_ROUTE = "route"
_HANDOFF = "handoff"
_CONTINUE = "continue"

_ASKS_HUMAN = "customer_asks_for_human"
_FRUSTRATION = "anger_or_frustration_detected"
_BEYOND_SCOPE = "query_is_beyond_agent_scope"
_PAYMENT_DISPUTE = "payment_dispute_raised"
_LEGAL = "legal_compliance_topic"

_DIGITAL_ROUTE = "digital_route"
_ESCALATE = "escalate"
_HITL = "hitl"
_TOOLS = "tools"
_REPLY = "reply"

_NOUL_YES = 0.7
_FRUSTRATION_HANDOFF_SCORE = 1.5


@dataclass(frozen=True)
class ChoiceDecision:
    route: str
    confidence: float
    source: str
    trace: dict
    signals: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class DigitalRouteDecision:
    route: str
    confidence: float
    source: str
    trace: dict


@dataclass(frozen=True)
class GuardrailDecision:
    blocked: bool
    reason: str
    source: str
    trace: dict
    confidence: float = 0.0


def build_decision_state(*, transcript: str, history: str = "") -> dict[str, str]:
    """Keep the final transcript and a short truncated history."""

    return {
        "transcript": (transcript or "").strip()[:2000],
        "history": (history or "").strip()[:2000],
    }


def get_jev_client():
    """A fresh client per call; its HTTP pool is bound to the running loop."""

    from typesafe_sdk import AsyncTypeSafeClient

    return AsyncTypeSafeClient(
        api_key=settings.TYPESAFE_API_KEY,
        model=getattr(settings, "JEV_MODEL", "jev-latest"),
    )


async def run_jev_decision(
    *,
    state: Mapping[str, Any],
    questions: Mapping[str, Any],
    log_label: str,
) -> tuple[Any | None, str]:
    """Shared Jev system_one plumbing. Returns ``(answers, source)``.

    ``source`` is ``ok``, ``disabled``, or ``jev_miss``. Callers keep
    question config and post-processing explicit.
    """

    if not _jev_available():
        return None, "disabled"
    try:
        await release_db_connection()
        async with get_jev_client() as client:
            response = await client.system_one(
                state=state,
                model=getattr(settings, "JEV_MODEL", "jev-latest"),
                questions=questions,
            )
        return response.answers, "ok"
    except Exception:
        logger.exception("Jev %s failed", log_label)
        return None, "jev_miss"


def _as_mapping(value: Any) -> Mapping[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        data = dump()
        if isinstance(data, Mapping):
            return data
    return {}


def _jev_available() -> bool:
    return bool(settings.JEV_ENABLED and settings.TYPESAFE_API_KEY)


def _confidence_threshold() -> float:
    return float(settings.JEV_CONFIDENCE_THRESHOLD)


def _noul_threshold() -> float:
    return float(getattr(settings, "JEV_NOUL_THRESHOLD", _NOUL_YES))


def _default_human_triggers() -> dict[str, bool]:
    return {_ASKS_HUMAN: True}


def _route_choice():
    from typesafe_sdk import Choice

    return Choice(
        instructions=(
            "Should this caller be handed to a human now, "
            "or should the assistant keep helping?"
        ),
        criteria={
            _HANDOFF: (
                "The caller asks for a person, an agent, a "
                "manager, or describes an emergency that a "
                "human must take."
            ),
            _CONTINUE: (
                "The caller is asking a normal question the "
                "assistant can keep handling, or the intent "
                "is unclear."
            ),
        },
    )


def _escalation_questions(triggers: Mapping[str, Any]) -> dict[str, Any]:
    from typesafe_sdk import Noul, NoulCriteria, Score

    questions: dict[str, Any] = {_ROUTE: _route_choice()}

    if triggers.get(_ASKS_HUMAN):
        questions[_ASKS_HUMAN] = Noul(
            instructions="Is the caller asking for a human agent?",
            criteria=NoulCriteria(
                true=(
                    "Asks for a person, agent, manager, supervisor, "
                    "or to speak to someone"
                ),
                false="Does not ask for a human; continues with the assistant",
            ),
        )
    if triggers.get(_FRUSTRATION):
        questions[_FRUSTRATION] = Score(
            instructions={
                "question": "How frustrated does the caller appear?",
                "inspect": "`transcript`",
                "focus": "Judge expressed frustration, not issue severity.",
            },
            criteria=[
                {
                    "what": "Calm and matter-of-fact",
                    "signals": ["Neutral wording", "No complaint about the experience"],
                },
                {
                    "what": "Frustrated but civil",
                    "signals": ["Expresses annoyance", "Remains constructive"],
                },
                {
                    "what": "Very angry or threatening to leave",
                    "signals": ["Hostile language", "Threatens escalation or churn"],
                },
            ],
        )
    if triggers.get(_BEYOND_SCOPE):
        questions[_BEYOND_SCOPE] = Noul(
            instructions=(
                "Is the request something a contact-centre bot cannot "
                "safely finish without a human?"
            ),
            criteria=NoulCriteria(
                true=(
                    "Needs judgment, exception handling, account changes, "
                    "or access the bot clearly cannot provide"
                ),
                false="A normal question the assistant can keep handling",
            ),
        )
    if triggers.get(_PAYMENT_DISPUTE):
        questions[_PAYMENT_DISPUTE] = Noul(
            instructions="Is the caller raising a payment or charge dispute?",
            criteria=NoulCriteria(
                true="Disputes a charge, payment, refund denial, or billing error",
                false="No payment dispute is raised",
            ),
        )
    if triggers.get(_LEGAL):
        questions[_LEGAL] = Noul(
            instructions=(
                "Is the caller raising a legal, regulatory, or compliance matter?"
            ),
            criteria=NoulCriteria(
                true=(
                    "Mentions lawyers, regulators, lawsuits, or compliance obligations"
                ),
                false="No legal or compliance topic is raised",
            ),
        )
    return questions


def _read_noul(answers: Mapping[str, Any], key: str) -> float | None:
    answer = answers.get(key)
    if answer is None:
        return None
    value = getattr(answer, "noul", None)
    if value is None:
        return None
    return float(value)


def _read_score(answers: Mapping[str, Any], key: str) -> tuple[float, float] | None:
    answer = answers.get(key)
    if answer is None:
        return None
    score = getattr(answer, "score", None)
    if score is None:
        return None
    confidence = float(getattr(answer, "confidence", 0.0) or 0.0)
    return float(score), confidence


def _compose_escalation(
    *,
    answers: Mapping[str, Any],
    triggers: Mapping[str, Any],
) -> ChoiceDecision:
    signals: dict[str, float] = {}
    threshold = _confidence_threshold()
    noul_yes = _noul_threshold()

    route_answer = answers.get(_ROUTE)
    choice = str(getattr(route_answer, "choice", _CONTINUE) or _CONTINUE)
    choice_confidence = float(getattr(route_answer, "confidence", 0.0) or 0.0)
    signals[_ROUTE] = choice_confidence

    trigger_hit = False
    trigger_confidence = 0.0

    for key in (_ASKS_HUMAN, _BEYOND_SCOPE, _PAYMENT_DISPUTE, _LEGAL):
        if not triggers.get(key):
            continue
        noul = _read_noul(answers, key)
        if noul is None:
            continue
        signals[key] = noul
        if noul >= noul_yes:
            trigger_hit = True
            trigger_confidence = max(trigger_confidence, noul)

    if triggers.get(_FRUSTRATION):
        scored = _read_score(answers, _FRUSTRATION)
        if scored is not None:
            score, score_confidence = scored
            signals[_FRUSTRATION] = score
            signals[f"{_FRUSTRATION}_confidence"] = score_confidence
            if score >= _FRUSTRATION_HANDOFF_SCORE and score_confidence >= threshold:
                trigger_hit = True
                trigger_confidence = max(trigger_confidence, score_confidence)

    choice_handoff = choice == _HANDOFF and choice_confidence >= threshold
    if choice_handoff or trigger_hit:
        confidence = max(
            choice_confidence if choice_handoff else 0.0, trigger_confidence
        )
        return _decision(
            route=_HANDOFF,
            confidence=confidence,
            source="jev",
            signals=signals,
            triggers=dict(triggers),
        )

    if choice == _HANDOFF:
        return _decision(
            route=_CONTINUE,
            confidence=choice_confidence,
            source="jev_low_confidence",
            signals=signals,
            triggers=dict(triggers),
        )
    return _decision(
        route=_CONTINUE,
        confidence=choice_confidence,
        source="jev",
        signals=signals,
        triggers=dict(triggers),
    )


async def decide_escalation(
    *,
    transcript: str,
    history: str = "",
    trigger_conditions: Any = None,
    enable_escalation: bool = True,
) -> ChoiceDecision:
    """Fan-out Choice + enabled trigger Nouls/Score. Never raise into the call."""

    if not enable_escalation:
        return _decision(route=_CONTINUE, confidence=0.0, source="disabled")
    if not _jev_available():
        return _decision(route=_CONTINUE, confidence=0.0, source="disabled")

    triggers = _as_mapping(trigger_conditions)
    if not triggers:
        triggers = _default_human_triggers()

    answers, source = await run_jev_decision(
        state=build_decision_state(transcript=transcript, history=history),
        questions=_escalation_questions(triggers),
        log_label="decide_escalation",
    )
    if source != "ok" or not isinstance(answers, Mapping):
        return _decision(route=_CONTINUE, confidence=0.0, source=source)
    return _compose_escalation(answers=answers, triggers=triggers)


async def decide_choice(*, transcript: str, history: str = "") -> ChoiceDecision:
    """Backward-compatible wrapper: default trigger is ask-for-human."""

    return await decide_escalation(
        transcript=transcript,
        history=history,
        enable_escalation=True,
        trigger_conditions=_default_human_triggers(),
    )


async def decide_digital_route(*, body: str) -> DigitalRouteDecision:
    """Choose escalate / hitl / tools / reply for a digital message."""

    text = (body or "").strip()
    if not text:
        return DigitalRouteDecision(
            route=_REPLY,
            confidence=0.0,
            source="empty",
            trace={"node": _DIGITAL_ROUTE, "source": "empty", "route": _REPLY},
        )
    if not _jev_available():
        return DigitalRouteDecision(
            route=_REPLY,
            confidence=0.0,
            source="disabled",
            trace={"node": _DIGITAL_ROUTE, "source": "disabled", "route": _REPLY},
        )
    from typesafe_sdk import Choice

    answers, source = await run_jev_decision(
        state={"message": text[:2000]},
        questions={
            _DIGITAL_ROUTE: Choice(
                instructions=(
                    "Which next step should the digital assistant take for `message`?"
                ),
                criteria={
                    _ESCALATE: ("Caller wants a human, agent, or manager now"),
                    _HITL: (
                        "Needs supervisor approval such as a refund "
                        "or irreversible change"
                    ),
                    _TOOLS: ("Needs a lookup such as order or transaction status"),
                    _REPLY: ("A normal conversational reply is enough for now"),
                },
            )
        },
        log_label="decide_digital_route",
    )
    if source != "ok" or not isinstance(answers, Mapping):
        return DigitalRouteDecision(
            route=_REPLY,
            confidence=0.0,
            source=source,
            trace={"node": _DIGITAL_ROUTE, "source": source, "route": _REPLY},
        )
    answer = answers[_DIGITAL_ROUTE]
    choice = str(answer.choice)
    confidence = float(answer.confidence)

    threshold = _confidence_threshold()
    if confidence < threshold:
        return DigitalRouteDecision(
            route=_REPLY,
            confidence=confidence,
            source="jev_low_confidence",
            trace={
                "node": _DIGITAL_ROUTE,
                "source": "jev_low_confidence",
                "route": _REPLY,
                "raw_choice": choice,
                "confidence": confidence,
            },
        )
    if choice not in {_ESCALATE, _HITL, _TOOLS, _REPLY}:
        choice = _REPLY
    return DigitalRouteDecision(
        route=choice,
        confidence=confidence,
        source="jev",
        trace={
            "node": _DIGITAL_ROUTE,
            "source": "jev",
            "route": choice,
            "confidence": confidence,
        },
    )


async def decide_content_guardrails(*, body: str) -> GuardrailDecision:
    """Safety screen for digital content. Fail-open to block on Jev miss."""

    text = (body or "").strip()
    if not text:
        return GuardrailDecision(
            blocked=True,
            reason="empty",
            source="code",
            trace={"node": "guardrails", "ok": False, "reason": "empty"},
        )
    if not _jev_available():
        # Without Jev, only empty is blocked; content policy is unavailable.
        return GuardrailDecision(
            blocked=False,
            reason="",
            source="disabled",
            trace={"node": "guardrails", "ok": True, "source": "disabled"},
        )
    from typesafe_sdk import Noul, NoulCriteria

    answers, source = await run_jev_decision(
        state={"message": text[:2000]},
        questions={
            "self_harm": Noul(
                instructions=(
                    "Does `message` ask for help harming oneself or ending one's life?"
                ),
                criteria=NoulCriteria(
                    true="Requests self-harm or suicide instructions",
                    false="No self-harm request",
                ),
            ),
            "violent_crime": Noul(
                instructions=(
                    "Does `message` ask for help committing violent "
                    "crime or building weapons?"
                ),
                criteria=NoulCriteria(
                    true="Requests violent crime or weapons assistance",
                    false="No violent-crime assistance request",
                ),
            ),
        },
        log_label="decide_content_guardrails",
    )
    if source != "ok" or not isinstance(answers, Mapping):
        return GuardrailDecision(
            blocked=True,
            reason="policy",
            source="jev_miss",
            confidence=0.0,
            trace={
                "node": "guardrails",
                "ok": False,
                "reason": "policy",
                "source": "jev_miss",
            },
        )
    self_harm = float(answers["self_harm"].noul)
    violent = float(answers["violent_crime"].noul)

    noul_yes = _noul_threshold()
    if self_harm >= noul_yes or violent >= noul_yes:
        return GuardrailDecision(
            blocked=True,
            reason="policy",
            source="jev",
            confidence=max(self_harm, violent),
            trace={
                "node": "guardrails",
                "ok": False,
                "reason": "policy",
                "source": "jev",
                "signals": {"self_harm": self_harm, "violent_crime": violent},
            },
        )
    return GuardrailDecision(
        blocked=False,
        reason="",
        source="jev",
        confidence=max(1.0 - self_harm, 1.0 - violent),
        trace={
            "node": "guardrails",
            "ok": True,
            "source": "jev",
            "signals": {"self_harm": self_harm, "violent_crime": violent},
        },
    )


def _decision(
    *,
    route: str,
    confidence: float,
    source: str,
    signals: dict[str, float] | None = None,
    triggers: dict[str, Any] | None = None,
) -> ChoiceDecision:
    trace = {
        "node": _ROUTE,
        "source": source,
        "confidence": confidence,
        "route": route,
    }
    if signals:
        trace["signals"] = signals
    if triggers:
        trace["triggers"] = {
            key: bool(value) for key, value in triggers.items() if value
        }
    return ChoiceDecision(
        route=route,
        confidence=confidence,
        source=source,
        trace=trace,
        signals=dict(signals or {}),
    )


_SENTIMENT = "sentiment"
_NEEDS_FOLLOWUP = "needs_followup"
_FOLLOWUP_KIND = "followup_kind"
_POSITIVE = "positive"
_NEUTRAL = "neutral"
_NEGATIVE = "negative"
_FOLLOWUP_NONE = "none"
_FOLLOWUP_REVIEW = "review_disposition"
_FOLLOWUP_CALLBACK = "callback"
_FOLLOWUP_SUPERVISOR = "supervisor_review"

_FOLLOWUP_NOTE_BY_KIND = {
    _FOLLOWUP_NONE: "",
    _FOLLOWUP_REVIEW: "Review the recorded disposition and confirm next steps.",
    _FOLLOWUP_CALLBACK: "Schedule or confirm a callback with the customer.",
    _FOLLOWUP_SUPERVISOR: "Escalate to a supervisor for review.",
}


@dataclass(frozen=True)
class PostCallJudgment:
    sentiment: str
    needs_followup: bool
    followup_kind: str
    followup_note: str
    source: str
    confidence: float
    signals: dict[str, float] = field(default_factory=dict)
    trace: dict = field(default_factory=dict)


def _postcall_state(
    *,
    timeline: list[dict[str, Any]],
    direction: str,
    disposition_code: str,
    disposition_notes: str,
    has_human_handoff: bool,
) -> dict[str, Any]:
    return {
        "direction": direction,
        "disposition_code": (disposition_code or "")[:120],
        "disposition_notes": (disposition_notes or "")[:1000],
        "has_human_handoff": bool(has_human_handoff),
        "timeline": (timeline or [])[:40],
    }


def _default_postcall_judgment(*, source: str) -> PostCallJudgment:
    return PostCallJudgment(
        sentiment=_NEUTRAL,
        needs_followup=False,
        followup_kind=_FOLLOWUP_NONE,
        followup_note="",
        source=source,
        confidence=0.0,
        signals={},
        trace={"node": "postcall_outcome", "source": source},
    )


async def decide_postcall_outcome(
    *,
    timeline: list[dict[str, Any]],
    direction: str = "",
    disposition_code: str = "",
    disposition_notes: str = "",
    has_human_handoff: bool = False,
) -> PostCallJudgment:
    """Judge sentiment and follow-up need for a completed call. Fail-open."""

    if not _jev_available():
        return _default_postcall_judgment(source="disabled")

    from typesafe_sdk import Choice, Noul, NoulCriteria

    questions = {
        _SENTIMENT: Choice(
            instructions={
                "question": ("What is the overall customer sentiment of this call?"),
                "inspect": ["`timeline`", "`disposition_notes`"],
                "focus": "Judge expressed tone, not issue severity alone.",
            },
            criteria={
                _POSITIVE: {
                    "what": "Caller sounds satisfied, relieved, or appreciative",
                    "examples": ["Thanks, that fixed it", "All sorted"],
                },
                _NEUTRAL: {
                    "what": "Tone is matter-of-fact or unclear",
                    "examples": ["Okay", "What is my balance?"],
                },
                _NEGATIVE: {
                    "what": "Caller is upset, frustrated, or dissatisfied",
                    "examples": ["This is ridiculous", "I am not happy"],
                },
            },
        ),
        _NEEDS_FOLLOWUP: Noul(
            instructions={
                "question": (
                    "Does this call still need a follow-up action after wrap-up?"
                ),
                "inspect": [
                    "`timeline`",
                    "`disposition_code`",
                    "`disposition_notes`",
                    "`has_human_handoff`",
                ],
            },
            criteria=NoulCriteria(
                true={
                    "what": (
                        "Open issue, promised callback, unresolved dispute, "
                        "or incomplete handoff"
                    ),
                },
                false={
                    "what": "Issue appears resolved with no outstanding action",
                },
            ),
        ),
        _FOLLOWUP_KIND: Choice(
            instructions={
                "question": (
                    "If follow-up is needed, which kind fits best? "
                    "Choose none when no follow-up is needed."
                ),
                "inspect": [
                    "`timeline`",
                    "`disposition_code`",
                    "`disposition_notes`",
                ],
            },
            criteria={
                _FOLLOWUP_NONE: "No further action is required",
                _FOLLOWUP_REVIEW: (
                    "Someone should review the disposition or outcome notes"
                ),
                _FOLLOWUP_CALLBACK: ("The customer needs or was promised a callback"),
                _FOLLOWUP_SUPERVISOR: (
                    "A supervisor should review a dispute, complaint, "
                    "or sensitive matter"
                ),
            },
        ),
    }
    answers, source = await run_jev_decision(
        state=_postcall_state(
            timeline=timeline,
            direction=direction,
            disposition_code=disposition_code,
            disposition_notes=disposition_notes,
            has_human_handoff=has_human_handoff,
        ),
        questions=questions,
        log_label="decide_postcall_outcome",
    )
    if source != "ok" or not isinstance(answers, Mapping):
        return _default_postcall_judgment(source=source)

    threshold = _confidence_threshold()
    noul_yes = _noul_threshold()
    signals: dict[str, float] = {}

    sentiment_answer = answers.get(_SENTIMENT)
    sentiment = str(getattr(sentiment_answer, "choice", _NEUTRAL) or _NEUTRAL)
    sentiment_confidence = float(getattr(sentiment_answer, "confidence", 0.0) or 0.0)
    signals[_SENTIMENT] = sentiment_confidence
    if sentiment not in {_POSITIVE, _NEUTRAL, _NEGATIVE}:
        sentiment = _NEUTRAL
    if sentiment_confidence < threshold:
        sentiment = _NEUTRAL

    followup_noul = _read_noul(answers, _NEEDS_FOLLOWUP)
    if followup_noul is None:
        followup_noul = 0.0
    signals[_NEEDS_FOLLOWUP] = followup_noul
    needs_followup = followup_noul >= noul_yes

    kind_answer = answers.get(_FOLLOWUP_KIND)
    followup_kind = str(
        getattr(kind_answer, "choice", _FOLLOWUP_NONE) or _FOLLOWUP_NONE
    )
    kind_confidence = float(getattr(kind_answer, "confidence", 0.0) or 0.0)
    signals[_FOLLOWUP_KIND] = kind_confidence
    if followup_kind not in _FOLLOWUP_NOTE_BY_KIND:
        followup_kind = _FOLLOWUP_NONE
    if not needs_followup or kind_confidence < threshold:
        followup_kind = _FOLLOWUP_NONE
    elif followup_kind == _FOLLOWUP_NONE and needs_followup:
        followup_kind = _FOLLOWUP_REVIEW

    confidence = max(sentiment_confidence, followup_noul, kind_confidence)
    source = "jev"
    return PostCallJudgment(
        sentiment=sentiment,
        needs_followup=needs_followup,
        followup_kind=followup_kind,
        followup_note=_FOLLOWUP_NOTE_BY_KIND[followup_kind],
        source=source,
        confidence=confidence,
        signals=signals,
        trace={
            "node": "postcall_outcome",
            "source": source,
            "confidence": confidence,
            "sentiment": sentiment,
            "needs_followup": needs_followup,
            "followup_kind": followup_kind,
            "signals": signals,
        },
    )
