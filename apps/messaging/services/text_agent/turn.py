"""One turn of the AI agent: read what the customer wrote, answer, send."""

import asyncio
import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import F, Q
from django.utils import timezone

from apps.ai_core.decisions import decide_content_guardrails
from apps.ai_core.usage import ai_job
from apps.common.base_service import BaseService
from apps.common.exceptions import (
    NotFoundError,
    ServiceUnavailableError,
    ValidationError,
)
from apps.interactions.models import Interaction
from apps.messaging.models import Message, MessagingChannel, TextAgentTurn
from apps.messaging.services.conversation.outbound import channel_for, send_outbound
from apps.messaging.services.text_agent import history as history_svc
from apps.messaging.services.text_agent import media, people, usage
from apps.messaging.services.text_agent.figures import (
    CANNOT_CONFIRM,
    REWRITE,
    unsupported_amounts,
)
from apps.messaging.services.text_agent.prompt import (
    system_prompt,
    text_config,
    writing_section,
)
from apps.messaging.services.text_agent.session import (
    LEFT_TO_WORKFLOW,
    leave_to_workflow,
    open_text_session,
)
from apps.messaging.services.text_agent.toolbox import LiveToolbox, load_live_toolbox
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.handoff.triage import triage_voice_turn
from apps.voice_agents.services.sessions.background import background_for
from apps.voice_agents.services.sessions.call_clock import local_now
from apps.voice_agents.services.sessions.identity_methods import rules_for
from apps.voice_agents.services.testing import suite_engine
from apps.voice_agents.services.testing.text_tools import agent_turn
from apps.voice_agents.tools import compose_subagent

logger = logging.getLogger(__name__)

Action = TextAgentTurn.Action

_DECLINED = "I can't help with that. A colleague can assist if you need."
_GOODBYE = "Thank you for contacting us. Have a good day."
_GAVE_UP = (
    "Sorry, something went wrong on our side. I'm passing you to a colleague, who "
    "will reply to you here."
)
# Media is stored just after its message; a turn waits this long for it.
_MEDIA_WAIT = timedelta(minutes=2)


class AnswerCustomerService(BaseService):
    """Answer everything the customer has written since the last reply.

    Safe to repeat with the same ``turn_key``: a finished turn only sends its
    saved reply, and an unfinished one carries on from the tools it already used.
    """

    async def process(self, *, organisation_id, interaction_id, turn_key: str) -> dict:
        interaction = await _interaction(organisation_id, interaction_id)
        done = await TextAgentTurn.objects.filter(
            interaction=interaction,
            turn_key=turn_key,
            status=TextAgentTurn.Status.ANSWERED,
        ).afirst()
        if done is not None:
            return await _deliver(done, interaction)
        if interaction.is_terminal:
            return {"action": "finished"}

        silent = await _with_people(interaction)
        if silent:
            return silent

        turn = await _claim(interaction, turn_key)

        try:
            async with asyncio.timeout(settings.TEXT_AGENT_TURN_SECONDS):
                return await _answer(turn, interaction)
        except TimeoutError as exc:
            raise ServiceUnavailableError("The agent took too long.") from exc
        finally:
            await TextAgentTurn.objects.filter(pk=turn.pk).aupdate(claimed_at=None)


class GiveUpTurnService(BaseService):
    """The agent could not answer after several tries: apologise and hand over."""

    async def process(self, *, organisation_id, interaction_id, turn_key: str) -> dict:
        interaction = await _interaction(organisation_id, interaction_id)
        if interaction.is_terminal:
            return {"action": "finished"}

        silent = await _with_people(interaction)
        if silent:
            return silent

        channel = await channel_for(interaction, organisation_id=organisation_id)
        session = await open_text_session(
            interaction_id=interaction.pk, channel_id=channel.pk
        )
        already_waiting = people.is_waiting(interaction)

        result = await people.pass_to_people(
            interaction=interaction,
            session=session,
            reason="The AI agent could not reply",
        )

        if not already_waiting:
            text = _GAVE_UP if result == people.RESERVED else people.NOBODY_FREE_TEXT
            try:
                await send_outbound(
                    organisation_id=organisation_id,
                    interaction_id=interaction.pk,
                    body=text,
                    idempotency_key=f"text-gave-up:{interaction.pk}:{turn_key}"[:128],
                )
            except Exception:  # noqa: BLE001 - people have it either way
                logger.exception("could not apologise interaction=%s", interaction.pk)

        return {"action": Action.WITH_PEOPLE, "waiting_for_person": True}


async def _interaction(organisation_id, interaction_id) -> Interaction:
    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")

    return interaction


async def _with_people(interaction: Interaction) -> dict | None:
    """The answer when people have the conversation, so the AI stays silent."""

    holder = await people.who_has(interaction.pk)
    if holder == people.AI:
        return None
    if holder == people.PERSON:
        await people.leave_to_person(interaction.pk)

    return {
        "action": Action.WITH_PEOPLE,
        "waiting_for_person": holder == people.OFFERED,
    }


async def _claim(interaction: Interaction, turn_key: str) -> TextAgentTurn:
    turn, _created = await TextAgentTurn.objects.aget_or_create(
        interaction=interaction,
        turn_key=turn_key,
        defaults={"organisation_id": interaction.organisation_id},
    )

    now = timezone.now()
    abandoned = now - timedelta(seconds=settings.TEXT_AGENT_TURN_SECONDS + 10)
    won = (
        await TextAgentTurn.objects.filter(pk=turn.pk)
        .filter(Q(claimed_at__isnull=True) | Q(claimed_at__lt=abandoned))
        .aupdate(claimed_at=now, attempts=F("attempts") + 1)
    )
    if not won:
        raise ServiceUnavailableError("This turn is already running.")

    return turn


async def _answer(turn: TextAgentTurn, interaction: Interaction) -> dict:
    conversation = await history_svc.load_conversation(interaction, turn=turn)
    if not conversation.unanswered:
        # Another turn answered this message together with its own.
        await turn.adelete()
        return _outcome(Action.REPLIED, interaction)

    _wait_for_media(conversation.unanswered)
    turn.message_ids = [str(row.pk) for row in conversation.unanswered]

    channel = await channel_for(interaction, organisation_id=turn.organisation_id)
    session = await open_text_session(
        interaction_id=interaction.pk, channel_id=channel.pk
    )
    turn.voice_session_id = session.pk if session else None  # type: ignore[attr-defined]
    allowance = await usage.allowance_for(turn.organisation_id)

    if session is None:
        await _to_people(turn, interaction, None, "No AI agent answers this channel")
    elif not allowance.can_answer:
        await _to_people(turn, interaction, session, "AI messaging credits are used up")
    else:
        seconds = await media.understand(conversation.unanswered)
        stopped = await _check_first(turn, interaction, session, conversation)
        if not stopped:
            async with ai_job("text_agent", organisation_id=turn.organisation_id):
                await _ask_agent(turn, interaction, session, channel, conversation)

        turn.credits = usage.credits_for(
            tokens=turn.input_tokens + turn.output_tokens, audio_seconds=seconds
        )

    await usage.finish_turn(turn=turn, included=allowance.included)
    return await _deliver(turn, interaction)


def _wait_for_media(messages: list[Message]) -> None:
    for message in messages:
        pending = (message.raw or {}).get("media_pending")
        if pending and timezone.now() - message.created_at < _MEDIA_WAIT:
            raise ServiceUnavailableError("A file is still being saved.")


async def _to_people(
    turn: TextAgentTurn,
    interaction: Interaction,
    session: VoiceSession | None,
    reason: str,
) -> None:
    """Hand over without asking the model. A waiting customer is told only once."""

    already_waiting = people.is_waiting(interaction)
    result = await people.pass_to_people(
        interaction=interaction, session=session, reason=reason
    )

    if session is not None and session.workflow_run_id:
        await leave_to_workflow(session_id=session.pk)

    turn.action = Action.WITH_PEOPLE

    if result == people.RESERVED:
        turn.reply = _handover_words(session)
    elif not already_waiting:
        turn.reply = people.NOBODY_FREE_TEXT


def _handover_words(session: VoiceSession | None) -> str:
    version = session.voice_agent_version if session else None
    escalation = ((version.config if version else None) or {}).get("escalation_config")
    chosen = str((escalation or {}).get("handoff_message") or "").strip()

    return chosen or people.HANDED_OVER_TEXT


async def _check_first(
    turn: TextAgentTurn,
    interaction: Interaction,
    session: VoiceSession,
    conversation: history_svc.Conversation,
) -> bool:
    """The safety check and "step in automatically". True when they settled it.

    If a check is down the agent still answers, under its own guardrails, as on
    a call.
    """

    said = "\n".join(media.describe(row) for row in conversation.unanswered)
    safety = await decide_content_guardrails(body=said)
    if safety.blocked and safety.reason == "policy":
        signals = safety.trace.get("signals") or {}
        if signals.get("self_harm", 0) >= signals.get("violent_crime", 0):
            await _to_people(turn, interaction, session, "The customer may be at risk")
        else:
            turn.reply = _DECLINED

        return True

    if people.is_waiting(interaction) or turn.tool_rows:
        return False  # already asked for a person, or carrying on a retried turn

    earlier = "\n".join(
        f"{row['role']}: {row['content']}"
        for row in conversation.earlier_rows()[-8:]
        if row.get("content")
    )

    route = await triage_voice_turn(session=session, transcript=said, history=earlier)
    if route["route"] == "handoff":
        await _to_people(turn, interaction, session, "The customer asked for a person")
        return True

    return False


async def _ask_agent(
    turn: TextAgentTurn,
    interaction: Interaction,
    session: VoiceSession,
    channel: MessagingChannel,
    conversation: history_svc.Conversation,
) -> None:
    """Have the agent write its reply to the waiting messages.

    The history is shortened to fit, then the rules, customer background and tools
    are put together. After the reply, a handoff or goodbye is given fallback words
    so the customer is never left with silence. No reply at all is an error, so the
    turn is tried again.
    """

    now = await local_now(
        organisation_id=turn.organisation_id,
        contact_centre_id=interaction.contact_centre_id,
    )
    version = session.voice_agent_version
    config = text_config((version.config if version else None) or {})
    model = suite_engine.agent_model(config)
    spare_tokens = await history_svc.shorten(
        conversation, turn=turn, model=suite_engine.small_model(config)
    )
    await history_svc.reopen_photos(conversation)

    section = writing_section(
        config=config,
        channel_name=(
            "WhatsApp"
            if channel.channel_type == MessagingChannel.ChannelType.WHATSAPP
            else "web chat"
        ),
    )

    if rules := await rules_for(session, config):
        section = f"{section}\n\n{rules}"
    if background := await background_for(session):
        section = f"{section}\n\n{background}"

    toolbox = await load_live_toolbox(
        session=session,
        turn=turn,
        config=config,
        section=section,
        waiting=people.is_waiting(interaction),
    )

    _restore_specialist(toolbox, conversation.earlier_rows() + toolbox.rows)

    history = history_svc.model_history(
        conversation,
        system=toolbox.system_prompt or system_prompt(config, section),
        latest=await media.as_model_rows(conversation.unanswered),
        tools=list(toolbox.rows),
        zone=now.tzinfo,
    )

    _resume(toolbox)
    answer = await agent_turn(model, history, toolbox)
    turn.input_tokens = answer.input_tokens + spare_tokens
    turn.output_tokens = answer.output_tokens
    turn.model = suite_engine.agent_model_name(config) or settings.AI_MODEL
    turn.reply = await _checked_reply(turn, answer.reply, history, model, toolbox)

    if toolbox.left_to_workflow:
        await leave_to_workflow(session_id=session.pk)

    if toolbox.handoff:
        turn.action = Action.WITH_PEOPLE
        turn.reply = turn.reply or _handover_words(session)
    elif toolbox.ended:
        turn.action = Action.ENDED
        turn.reply = turn.reply or _GOODBYE

    if not turn.reply:
        raise ServiceUnavailableError("The agent did not write a reply.")


def _restore_specialist(toolbox: LiveToolbox, rows: list[dict]) -> None:
    """Carry on with the specialist the conversation was moved to."""

    for row in reversed(rows):
        name = (row.get("output") or {}).get("sub_agent")
        if row.get("name") == "transfer_to_subagent" and name:
            try:
                toolbox.move_to(compose_subagent(toolbox.config, name))
            except ValidationError:
                pass  # renamed since; keep the main agent
            return


def _resume(toolbox: LiveToolbox) -> None:
    """A retried turn remembers that it already handed over or said goodbye."""

    done = {(row["name"], (row["output"] or {}).get("status")) for row in toolbox.rows}
    if ("request_human_handoff", "handed_over") in done:
        toolbox.handoff = toolbox.ended = True
        toolbox.left_to_workflow = bool(toolbox.session.workflow_run_id)

    if ("end_interaction", "ending") in done:
        toolbox.ended = True
        toolbox.left_to_workflow = bool(toolbox.session.workflow_run_id)


async def _checked_reply(
    turn: TextAgentTurn, reply: str, history: list[dict], model, toolbox: LiveToolbox
) -> str:
    """The reply, rewritten once if it has an amount nothing supports."""

    reply = reply.strip()
    invented = unsupported_amounts(reply, history)
    if not invented:
        return reply

    logger.info("reply had unsupported amounts turn=%s", turn.pk)
    history += [
        {"role": "assistant", "content": reply},
        {"role": "user", "content": REWRITE.format(amounts=", ".join(invented))},
    ]
    again = await model.bind_tools(toolbox.specs()).ainvoke(history)
    turn.input_tokens += again.input_tokens
    turn.output_tokens += again.output_tokens
    rewritten = again.content.strip()
    if not rewritten or unsupported_amounts(rewritten, history[:-2]):
        return CANNOT_CONFIRM

    return rewritten


async def _deliver(turn: TextAgentTurn, interaction: Interaction) -> dict:
    """Send the saved reply, unless a person took over while it was written."""

    if turn.action != Action.WITH_PEOPLE:
        silent = await _with_people(interaction)
        if silent:
            return silent

    if turn.reply:
        await send_outbound(
            organisation_id=turn.organisation_id,
            interaction_id=interaction.pk,
            body=turn.reply,
            idempotency_key=history_svc.turn_message_key(turn.pk),
        )

    if await VoiceSession.objects.filter(
        pk=turn.voice_session_id, termination_reason=LEFT_TO_WORKFLOW
    ).aexists():
        return {"action": "finished"}  # the workflow takes it from here

    await interaction.arefresh_from_db()
    return _outcome(turn.action, interaction)


def _outcome(action: str, interaction: Interaction) -> dict:
    waiting = action == Action.WITH_PEOPLE or people.is_waiting(interaction)
    return {"action": action, "waiting_for_person": waiting}
