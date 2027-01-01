"""Unit tests for voice_worker refactor helpers (knowledge, welcome, timeouts)."""

import ast
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from voice_worker.builders.agent.welcome import speak_welcome
from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools.knowledge_search import (
    search_with_status_update,
)
from voice_worker.builders.utils import resolve_user_away_timeout
from voice_worker.config.schemas import (
    AgentConfig,
    CallConfig,
    SpeechConfig,
    WelcomeConfig,
)
from voice_worker.config.settings import WorkerSettings
from voice_worker.jobs.job_metadata import parse_job_metadata

_WORKER_ROOT = Path(__file__).resolve().parents[2]


def _agent_ctx(*, client: MagicMock | None = None) -> VoiceAgentContext:
    return VoiceAgentContext(
        organisation_id="org-1",
        voice_session_id="vs-1",
        interaction_id="ix-1",
        config=AgentConfig(tools=["search_approved_knowledge"]),
        client=client or MagicMock(),
        verified_tools=("search_approved_knowledge",),
    )


async def test_knowledge_search_uses_closed_over_context():
    client = MagicMock()
    client.search_knowledge = AsyncMock(return_value={"matches": [{"id": "a"}]})
    ctx = _agent_ctx(client=client)
    session = MagicMock()
    session.generate_reply = AsyncMock()

    result = await search_with_status_update(session, ctx, "refund policy")

    assert result == {"matches": [{"id": "a"}]}
    client.search_knowledge.assert_awaited_once()
    kwargs = client.search_knowledge.await_args.kwargs
    assert kwargs["voice_session_id"] == "vs-1"
    assert kwargs["query"] == "refund policy"
    assert kwargs["idempotency_key"].startswith("knowledge:")


def test_build_knowledge_tool_requires_context():
    source = (_WORKER_ROOT / "builders" / "tools" / "knowledge_base.py").read_text()
    tree = ast.parse(source)
    fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "build_knowledge_tool"
    )

    arg_names = [arg.arg for arg in fn.args.args]
    assert arg_names == ["ctx"]
    assert (
        "build_knowledge_tool(self._ctx)"
        in (_WORKER_ROOT / "builders" / "tools" / "functions.py").read_text()
    )


async def test_speak_welcome_skips_when_user_speaks_first():
    session = MagicMock()
    session.say = AsyncMock()
    session.generate_reply = AsyncMock()
    config = AgentConfig(welcome_config=WelcomeConfig(user_speak_first=True))

    await speak_welcome(session, config)

    session.say.assert_not_called()
    session.generate_reply.assert_not_called()


async def test_speak_welcome_says_message_when_agent_speaks_first():
    session = MagicMock()
    session.say = AsyncMock()
    session.generate_reply = AsyncMock()

    config = AgentConfig(
        greeting="Fallback greeting",
        welcome_config=WelcomeConfig(
            message="Welcome to support.", user_speak_first=False
        ),
    )

    await speak_welcome(session, config)

    session.say.assert_awaited_once_with("Welcome to support.")
    session.generate_reply.assert_not_called()


async def test_speak_welcome_generate_reply_when_no_message():
    session = MagicMock()
    session.say = AsyncMock()
    session.generate_reply = AsyncMock()
    config = AgentConfig(
        greeting="",
        welcome_config=WelcomeConfig(message=None, user_speak_first=False),
    )

    await speak_welcome(session, config)

    session.say.assert_not_called()
    session.generate_reply.assert_awaited_once()


def test_resolve_user_away_timeout_is_the_reminder_interval():
    config = AgentConfig(
        speech_config=SpeechConfig(silence_reminder_interval=7),
        call_config=CallConfig(end_call_after_silence=45),
    )
    assert resolve_user_away_timeout(config) == 7.0


def test_resolve_user_away_timeout_falls_back_to_speech():
    config = AgentConfig(speech_config=SpeechConfig(silence_reminder_interval=8))
    assert resolve_user_away_timeout(config) == 8.0


def test_resolve_user_away_timeout_none_without_config():
    assert resolve_user_away_timeout(AgentConfig()) is None


def test_parse_job_metadata_valid_and_invalid():
    assert parse_job_metadata('{"room_name": "r1"}') == {"room_name": "r1"}
    assert parse_job_metadata(None) == {}
    assert parse_job_metadata("{not-json") == {}
    assert parse_job_metadata("[1, 2]") == {}


def test_speech_endpoints_parsed_as_typed_objects():
    settings = WorkerSettings(
        custom_speech_endpoints=(
            '{"ncair1/yoruba-asr": {"base_url": "https://asr.example",'
            ' "transport": "raw_audio", "response_text_key": "transcript"}}'
        )
    )

    endpoints = settings.speech_endpoints()
    assert "ncair1/yoruba-asr" in endpoints
    endpoint = endpoints["ncair1/yoruba-asr"]
    assert endpoint.base_url == "https://asr.example"
    assert endpoint.transport == "raw_audio"
    assert endpoint.model == "ncair1/yoruba-asr"
    assert endpoint.response_text_key == "transcript"
