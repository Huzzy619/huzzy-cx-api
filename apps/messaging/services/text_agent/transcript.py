"""A finished chat as a transcript, so it is summarised and graded like a call."""

from apps.interactions.models import CallTranscript, Interaction
from apps.interactions.services.transcripts.artifacts import store_transcript
from apps.messaging.models import Message, TextAgentTurn
from apps.messaging.services.text_agent.history import turn_message_key
from apps.messaging.services.text_agent.media import describe


async def ensure_chat_transcript(interaction: Interaction) -> None:
    """Does nothing for calls, or once the transcript is stored."""

    messages = [
        row
        async for row in Message.objects.filter(interaction=interaction)
        .prefetch_related("assets")
        .order_by("created_at", "id")
    ]
    if not messages:
        return
    if await CallTranscript.objects.filter(interaction=interaction).aexists():
        return

    turns = {
        turn_message_key(row.pk): row
        async for row in TextAgentTurn.objects.filter(interaction=interaction)
    }
    history: list[dict] = []
    for message in messages:
        at = message.created_at.timestamp()

        if message.direction == Message.Direction.INBOUND:
            role, turn = "user", None
        else:
            turn = turns.get(message.idempotency_key)
            role = "assistant" if turn else "agent"

        history += [
            {
                "type": "function_call_output",
                "name": row["name"],
                "output": str(row.get("output") or ""),
            }
            for row in (turn.tool_rows if turn else [])
        ]

        history.append(
            {
                "type": "message",
                "role": role,
                "content": describe(message),
                "created_at": at,
            }
        )

    await store_transcript(interaction=interaction, history=history, source="messages")
    # The model's working notes; VoiceToolInvocation keeps the audit record.
    await TextAgentTurn.objects.filter(interaction=interaction).aupdate(tool_rows=[])
