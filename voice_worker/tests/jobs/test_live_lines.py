"""Final lines of a call go to Kora for the live view, and never break the call."""

import asyncio
from unittest.mock import AsyncMock

from livekit.agents import ConversationItemAddedEvent
from livekit.agents.llm import ChatMessage

from voice_worker.jobs.voice_call.live_lines import attach_live_lines


class FakeSession:
    def __init__(self):
        self.handlers = {}

    def on(self, event):
        def register(handler):
            self.handlers[event] = handler
            return handler

        return register

    def say(self, role, text):
        item = ChatMessage(role=role, content=[text])
        self.handlers["conversation_item_added"](ConversationItemAddedEvent(item=item))


async def settle():
    await asyncio.sleep(0)
    await asyncio.sleep(0)


async def test_each_customer_and_agent_line_is_sent():
    session, client = FakeSession(), AsyncMock()
    attach_live_lines(session, client=client, voice_session_id="vs-1")
    session.say("user", "I was charged twice")
    session.say("assistant", "Let me check that for you")
    await settle()
    sent = [call.kwargs for call in client.live_line.await_args_list]
    assert [(s["role"], s["text"]) for s in sent] == [
        ("user", "I was charged twice"),
        ("assistant", "Let me check that for you"),
    ]
    assert all(s["voice_session_id"] == "vs-1" and s["spoken_at"] for s in sent)


async def test_system_and_empty_lines_are_not_sent():
    session, client = FakeSession(), AsyncMock()
    attach_live_lines(session, client=client, voice_session_id="vs-1")
    session.say("system", "You are a helpful agent")
    session.say("user", "   ")
    await settle()
    client.live_line.assert_not_awaited()


async def test_a_failed_send_is_swallowed():
    session, client = FakeSession(), AsyncMock()
    client.live_line.side_effect = TimeoutError("api down")
    attach_live_lines(session, client=client, voice_session_id="vs-1")
    session.say("user", "Hello?")
    await settle()
    client.live_line.assert_awaited_once()
