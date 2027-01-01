"""The agent dials, reports what happened, and handles machines."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit import api
from livekit.agents import AMDCategory, AMDReason

from voice_worker.builders.agent.class_builder import KoraVoiceAgent
from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.session import SessionBuilder
from voice_worker.call import outbound
from voice_worker.config.capabilities import Capabilities
from voice_worker.config.schemas import AgentConfig, CallConfig, WelcomeConfig

LOCAL = Capabilities(inference_credentials=False, cloud_transport=False)
CLOUD_CREDS = Capabilities(inference_credentials=True, cloud_transport=False)
CALL = {"attempt_id": "att-1", "phone_number": "+2348011111111", "trunk_id": "ST_out"}


def _job(*, joined=True):
    job = MagicMock()
    job.room.name = "out-att-1"
    job.room.remote_participants = {outbound.CALLEE_IDENTITY: 1} if joined else {}
    job.api.sip.create_sip_participant = AsyncMock()
    job.delete_room = AsyncMock()

    return job


class FakeAMD:
    built: list = []
    result = None

    def __init__(self, session, **kwargs):
        FakeAMD.built.append(kwargs)
        self.entered_before_dial = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self):
        return FakeAMD.result


def _verdict(category, *, reason=AMDReason.FINISHED, message=False, error=False):
    return MagicMock(
        category=category,
        reason=reason,
        voicemail_message_played=message,
        is_error=error,
    )


@pytest.fixture(autouse=True)
def _amd(monkeypatch):
    FakeAMD.built = []
    FakeAMD.result = _verdict(AMDCategory.HUMAN)
    monkeypatch.setattr(outbound, "AMD", FakeAMD)


async def _place(job, *, detect=False, capabilities=LOCAL):
    client = AsyncMock()
    answered = await outbound.place_outbound_call(
        job,
        MagicMock(),
        client,
        voice_session_id="vs-1",
        call=CALL,
        detect_voicemail=detect,
        capabilities=capabilities,
    )
    return answered, client


async def test_dials_and_waits_for_an_answer():
    job = _job()
    answered, client = await _place(job)

    assert answered is True
    (request,), _ = job.api.sip.create_sip_participant.await_args
    assert request.sip_trunk_id == "ST_out"
    assert request.sip_call_to == "+2348011111111"
    assert request.room_name == "out-att-1"
    assert request.participant_identity == outbound.CALLEE_IDENTITY
    assert request.wait_until_answered is True

    client.report_dial_outcome.assert_awaited_once_with(
        voice_session_id="vs-1",
        attempt_id="att-1",
        status="answered",
        sip_status_code=0,
    )

    assert FakeAMD.built == []
    job.delete_room.assert_not_awaited()


@pytest.mark.parametrize(
    ("code", "status"),
    [
        (486, "busy"),
        (600, "busy"),
        (603, "busy"),
        (408, "no_answer"),
        (480, "no_answer"),
        (487, "no_answer"),
        (503, "failed"),
        (404, "failed"),
    ],
)
async def test_unanswered_calls_are_reported_and_ended(code, status):
    job = _job()
    job.api.sip.create_sip_participant.side_effect = api.SipCallError(
        "unavailable", "sip failed", status=503, metadata={"sip_status_code": str(code)}
    )

    answered, client = await _place(job)

    assert answered is False

    client.report_dial_outcome.assert_awaited_once_with(
        voice_session_id="vs-1",
        attempt_id="att-1",
        status=status,
        sip_status_code=code,
    )

    job.delete_room.assert_awaited_once()
    job.shutdown.assert_called_once()


async def test_a_transport_failure_is_reported_as_failed():
    job = _job()
    job.api.sip.create_sip_participant.side_effect = TimeoutError()
    answered, client = await _place(job)
    assert answered is False
    assert client.report_dial_outcome.await_args.kwargs["status"] == "failed"


async def test_voicemail_detection_without_cloud_uses_the_agents_own_models():
    await _place(_job(), detect=True)
    (kwargs,) = FakeAMD.built
    assert kwargs["participant_identity"] == outbound.CALLEE_IDENTITY
    # Left unset, the SDK would pick LiveKit Inference models.
    assert kwargs["llm"] is None and kwargs["stt"] is None


async def test_voicemail_detection_with_cloud_creds_uses_sdk_defaults():
    await _place(_job(), detect=True, capabilities=CLOUD_CREDS)
    (kwargs,) = FakeAMD.built
    assert "llm" not in kwargs and "stt" not in kwargs


@pytest.mark.parametrize(
    ("verdict", "keeps_talking"),
    [
        (_verdict(AMDCategory.HUMAN), True),
        (_verdict(AMDCategory.MACHINE_VM, message=True), False),
        (_verdict(AMDCategory.MACHINE_UNAVAILABLE), False),
        (
            _verdict(
                AMDCategory.UNCERTAIN, reason=AMDReason.INTERNAL_ERROR, error=True
            ),
            False,
        ),
        (_verdict(AMDCategory.HUMAN, reason=AMDReason.PARTICIPANT_DISCONNECTED), False),
    ],
)
async def test_machine_results_end_the_call(verdict, keeps_talking):
    FakeAMD.result = verdict
    job = _job()
    answered, client = await _place(job, detect=True)
    assert answered is keeps_talking
    assert job.delete_room.await_count == (0 if keeps_talking else 1)
    assert client.record_event.await_args.kwargs["event_type"] == "voice_session.amd"


def _context(*, outbound_call: bool, **config):
    return VoiceAgentContext(
        organisation_id="org",
        voice_session_id="vs-1",
        interaction_id="ix",
        config=AgentConfig(
            welcome_config=WelcomeConfig(message="Hello there", user_speak_first=False),
            **config,
        ),
        client=AsyncMock(),
        outbound=outbound_call,
    )


def _agent(context):
    agent = KoraVoiceAgent(context)
    session = MagicMock()
    session.say = AsyncMock()
    type(agent).session = property(lambda self: session)

    return agent, session


@pytest.fixture
def _restore_session_property():
    original = KoraVoiceAgent.__dict__.get("session")
    yield

    if original is None:
        if "session" in KoraVoiceAgent.__dict__:
            del KoraVoiceAgent.session
    else:
        KoraVoiceAgent.session = original


async def test_outbound_agent_says_nothing_before_the_answer(
    _restore_session_property,
):
    context = _context(outbound_call=True, recording_required=True)
    agent, session = _agent(context)

    await agent.on_enter()

    session.say.assert_not_awaited()
    context.client.start_egress.assert_not_awaited()


async def test_after_answer_outbound_records_and_discloses_but_lets_them_speak(
    _restore_session_property,
):
    context = _context(
        outbound_call=True,
        recording_required=True,
        read_recording_disclosure=True,
        recording_disclosure="This call is recorded.",
    )

    agent, session = _agent(context)

    await agent.open_call(welcome=False)

    session.say.assert_awaited_once_with(
        "This call is recorded.", allow_interruptions=False
    )
    context.client.start_egress.assert_awaited_once()


async def test_inbound_agent_still_welcomes(_restore_session_property):
    agent, session = _agent(_context(outbound_call=False))
    await agent.on_enter()
    session.say.assert_awaited_once_with("Hello there")


def test_ivr_detection_is_no_longer_used_for_voicemail(monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(
        "voice_worker.builders.session.AgentSession",
        lambda **kwargs: seen.update(kwargs),
    )

    for name in ("STTBuilder", "TTSBuilder", "LLMBuilder"):
        monkeypatch.setattr(f"voice_worker.builders.session.{name}", MagicMock())

    monkeypatch.setattr("voice_worker.builders.session.build_vad", MagicMock)
    context = _context(outbound_call=True)
    context.config.call_config = CallConfig(voice_mail_detection=True)

    SessionBuilder(context).build()

    assert "ivr_detection" not in seen


@pytest.mark.parametrize(
    ("verdict", "reported"),
    [
        (_verdict(AMDCategory.HUMAN), "answered"),
        (_verdict(AMDCategory.MACHINE_UNAVAILABLE), "no_answer"),
        (_verdict(AMDCategory.HUMAN, error=True), "failed"),
        (
            _verdict(AMDCategory.HUMAN, reason=AMDReason.PARTICIPANT_DISCONNECTED),
            "no_answer",
        ),
        # A message was delivered: calling again would only leave another.
        (_verdict(AMDCategory.MACHINE_VM, message=True), "answered"),
    ],
)
async def test_with_voicemail_detection_the_report_follows_the_verdict(
    verdict, reported
):
    FakeAMD.result = verdict
    _, client = await _place(_job(), detect=True)
    statuses = [c.kwargs["status"] for c in client.report_dial_outcome.await_args_list]
    assert statuses == [reported]


async def test_a_callee_who_drops_before_detection_was_not_reached():
    _, client = await _place(_job(joined=False), detect=True)
    statuses = [c.kwargs["status"] for c in client.report_dial_outcome.await_args_list]
    assert statuses == ["no_answer"]


async def test_a_detector_that_raises_still_closes_the_attempt(monkeypatch):
    async def _boom(self):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(FakeAMD, "execute", _boom)
    job = _job()
    answered, client = await _place(job, detect=True)
    assert answered is False
    statuses = [c.kwargs["status"] for c in client.report_dial_outcome.await_args_list]
    assert statuses == ["failed"]
    job.delete_room.assert_awaited_once()
