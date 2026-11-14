"""Included HTTP chat test against a draft or published voice agent version."""

from __future__ import annotations

import uuid

from django.conf import settings

from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.voice_agents.models import ChatTestThread, VoiceAgent
from apps.voice_agents.services.sessions import resolve_version_for_simulation


def _stub_reply(*, config: dict, user_message: str) -> str:
    greeting = str(config.get("greeting") or "Hello")
    prompt = str(config.get("system_prompt") or "")
    lower = user_message.lower()
    if any(token in lower for token in ("human", "agent", "person", "representative")):
        return (
            "I can connect you with a specialist. In a voice Simulation, ask me to "
            "hand off and an Available agent will receive a Simulation offer."
        )
    if "hello" in lower or "hi" in lower:
        return greeting
    hint = prompt[:120].strip() if prompt else "your configured assistant"
    return (
        f"(Chat test) I heard: “{user_message[:200]}”. "
        f"Running as {hint}{'…' if prompt and len(prompt) > 120 else ''}."
    )


async def _openai_reply(*, config: dict, messages: list[dict]) -> str | None:
    api_key = getattr(settings, "OPENAI_API_KEY", "") or ""
    if not api_key:
        return None
    try:
        import httpx
    except ImportError:
        return None

    system = (
        config.get("system_prompt")
        or config.get("greeting")
        or "You are a helpful assistant."
    )
    model = str(config.get("model") or "gpt-4o-mini")
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}, *messages],
        "temperature": float(config.get("temperature") or 0.2),
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]
    except Exception:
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
    openai_messages = [
        {"role": row["role"], "content": row["content"]}
        for row in [*history, turn]
        if row.get("role") in {"user", "assistant"} and row.get("content")
    ]
    reply = await _openai_reply(config=version.config, messages=openai_messages)
    if not reply:
        reply = _stub_reply(config=version.config, user_message=message.strip())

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
