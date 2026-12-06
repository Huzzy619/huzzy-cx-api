"""Included HTTP chat test against a draft or published voice agent version."""

import logging
import uuid

from apps.ai_core import (
    build_chat_model,
    chat_model_configured,
    message_text,
    to_langchain_messages,
)
from apps.common.db import atomic_core, release_db_connection
from apps.common.exceptions import ServiceUnavailableError, ValidationError
from apps.voice_agents.models import ChatTestThread, VoiceAgent
from apps.voice_agents.provider_catalog import takes_temperature
from apps.voice_agents.services.sessions import resolve_version_for_simulation

logger = logging.getLogger(__name__)


async def _llm_reply(*, config: dict, messages: list[dict]) -> str | None:
    model = str(config.get("model") or "").strip() or None
    if not chat_model_configured(model=model):
        return None

    from apps.voice_agents.prompting import compose_prompt_from_config

    composed = compose_prompt_from_config(config)
    # Chat test is text modality even when the agent is voice-capable.
    system = composed.for_mode("text")
    try:
        llm = build_chat_model(
            model=model,
            temperature=(
                float(config.get("temperature") or 0.2)
                if takes_temperature(model)
                else None
            ),
            timeout=30,
        )
        await release_db_connection()
        response = await llm.ainvoke(to_langchain_messages(messages, system=system))
        text = message_text(response)
        return text or None
    except Exception:  # noqa: BLE001
        logger.exception("Chat test LLM reply failed")
        return None


async def run_chat_test(
    *,
    voice_agent: VoiceAgent,
    message: str,
    thread_id: str | None = None,
    version_id=None,
) -> dict:
    if not message.strip():
        raise ValidationError("message is required.")

    version, thread_key, history = await _open_thread(
        voice_agent_id=voice_agent.pk,
        thread_key=thread_id or str(uuid.uuid4()),
        version_id=version_id,
    )
    turn = {"role": "user", "content": message.strip()}
    history_messages = [
        {"role": row["role"], "content": row["content"]}
        for row in [*history, turn]
        if row.get("role") in {"user", "assistant"} and row.get("content")
    ]
    reply = await _llm_reply(config=version.config, messages=history_messages)
    if not reply:
        # Nothing is stored: a made-up reply would say nothing about the agent.
        raise ServiceUnavailableError(
            "The AI model did not answer. Check AI_MODEL and its API key."
        )

    messages = await _append_turn(
        voice_agent_id=voice_agent.pk,
        thread_key=thread_key,
        turns=[turn, {"role": "assistant", "content": reply}],
    )
    return {
        "thread_id": thread_key,
        "reply": reply,
        "messages": messages,
        "voice_agent_version_id": version.id,
        "simulation": True,
    }


@atomic_core
def _open_thread(*, voice_agent_id, thread_key: str, version_id=None):
    voice_agent = VoiceAgent.objects.select_related("active_version").get(
        pk=voice_agent_id
    )
    version = resolve_version_for_simulation(
        voice_agent=voice_agent, version_id=version_id
    )
    thread, _ = ChatTestThread.objects.select_for_update().get_or_create(
        organisation_id=voice_agent.organisation_id,
        voice_agent=voice_agent,
        thread_key=thread_key,
        defaults={
            "voice_agent_version": version,
            "messages": [],
        },
    )
    if thread.voice_agent_version_id != version.id:
        thread.voice_agent_version = version
        thread.save(update_fields=["voice_agent_version", "updated_at"])
    return version, thread.thread_key, list(thread.messages or [])


@atomic_core
def _append_turn(*, voice_agent_id, thread_key: str, turns: list[dict]) -> list:
    thread = ChatTestThread.objects.select_for_update().get(
        voice_agent_id=voice_agent_id, thread_key=thread_key
    )
    thread.messages = [*(thread.messages or []), *turns]
    thread.save(update_fields=["messages", "updated_at"])
    return thread.messages
