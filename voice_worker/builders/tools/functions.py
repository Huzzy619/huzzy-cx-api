"""LiveKit function tools backed by the Kora CX platform.

Only tools present in the platform allow-list (``config.tools``) are exposed,
so the model can never call a capability the platform did not authorise. Every
handler is a thin wrapper over :class:`KoraClient`; policy, identity
verification and idempotency are enforced server-side.
"""

import logging
from typing import Any

from livekit.agents import RunContext, function_tool, get_job_context
from livekit.agents.beta.tools import EndCallTool

from voice_worker.builders.agent.scope import apply_scope, find_sub_agent
from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools.idempotency import idempotency_key
from voice_worker.builders.tools.knowledge_base import build_knowledge_tool
from voice_worker.builders.tools.language import build_switch_language_tool
from voice_worker.call.hangup import WHATSAPP, hang_up
from voice_worker.config.constants import (
    TOOL_END_INTERACTION,
    TOOL_GET_SUPPORT_CASE,
    TOOL_HANDOFF,
    TOOL_KNOWLEDGE,
    TOOL_RAISE_TICKET,
    TOOL_RECALL,
    TOOL_SWITCH_LANGUAGE,
    TOOL_TRANSFER_SUBAGENT,
    TOOL_VERIFY_IDENTITY,
)

logger = logging.getLogger(__name__)

# Session event the platform treats as a handoff (see the API's session_events).
CALL_TRANSFERRED = "voice.call_transferred"


# LiveKit's end_call description tells the model not to generate text when it
# calls the tool, and its default output ("say goodbye to the user") was not
# enough to undo that: the model replied with nothing and the caller heard the
# line drop. So both strings ask for speech. They keep it to a goodbye because
# this tool runs once the caller is done: a recap here holds them on the line.
END_CALL_EXTRA_DESCRIPTION = (
    "Recap before this, when you ask whether there is anything else. Once the "
    "caller says goodbye or that they are done, call this tool straight away, "
    "without a recap. When it returns, speak a short goodbye."
)
END_CALL_CLOSING = (
    "The caller is done and the call is ending now. Say one short, warm goodbye "
    "out loud, under ten words. Do not recap the call, even if your instructions "
    "ask for a summary before ending. The only exception is something the caller "
    "needs and has not heard yet, such as a reference number: say just that "
    "first, in a few words."
)


class FunctionToolsBuilder:
    def __init__(
        self,
        ctx: VoiceAgentContext,
        *,
        allowed: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        self._ctx = ctx
        names = ctx.config.tools if allowed is None else allowed
        self._allowed = set(names)

    def build(self) -> list[Any]:
        """The tools this agent may call.

        The API's allowed list decides, and anything not on it is never shown to the
        model. A connected tool must also be switched on for this agent.
        """

        tools: list[Any] = []

        if TOOL_KNOWLEDGE in self._allowed:
            tools.append(build_knowledge_tool(self._ctx))
        if TOOL_VERIFY_IDENTITY in self._allowed:
            tools.append(self._build_verify_identity_tool())
        if TOOL_GET_SUPPORT_CASE in self._allowed:
            tools.append(self._build_get_support_case_tool())
        if TOOL_HANDOFF in self._allowed:
            tools.append(self._build_handoff_tool())
        if TOOL_END_INTERACTION in self._allowed:
            tools.append(self._build_end_call_tool())
        if TOOL_TRANSFER_SUBAGENT in self._allowed:
            tools.append(self._build_transfer_subagent_tool())
        if TOOL_SWITCH_LANGUAGE in self._allowed:
            tools.append(build_switch_language_tool(self._ctx))

        # Raising a ticket is built in, but its ticket types are the business's
        # own, so the platform describes it the way it describes integrations.
        # It also describes looking up earlier conversations.
        bound = {*self._ctx.config.integration_tools, TOOL_RAISE_TICKET, TOOL_RECALL}
        for spec in self._ctx.integration_tool_specs:
            if spec["name"] in bound and spec["name"] in self._allowed:
                tools.append(self._build_integration_tool(spec))

        return tools

    def _build_end_call_tool(self) -> Any:
        """LiveKit's EndCallTool, which the model knows as ``end_call``.

        It says goodbye, then ends the session (and the room). Before that the
        platform's ``end_interaction`` runs, so the call is recorded as ended
        by the agent and a workflow's agent step is completed.
        """

        ctx = self._ctx

        async def _record_end(_event: Any) -> None:
            try:
                await ctx.client.run_voice_tool(
                    voice_session_id=ctx.voice_session_id,
                    tool_name=TOOL_END_INTERACTION,
                    idempotency_key=idempotency_key("end"),
                    payload={"reason": "agent_ended_call"},
                )
            except Exception:  # noqa: BLE001 - ending the call matters more
                logger.exception("Could not record the end of the call")

        if ctx.channel != WHATSAPP:
            return EndCallTool(
                extra_description=END_CALL_EXTRA_DESCRIPTION,
                end_instructions=END_CALL_CLOSING,
                delete_room=True,
                ignore_on_enter=True,
                on_tool_called=_record_end,
            )

        async def _hang_up_after_goodbye(_event: Any) -> None:
            # This runs before the goodbye plays; shutdown runs after it.
            get_job_context().add_shutdown_callback(_hang_up)

        async def _hang_up() -> None:
            await hang_up(
                get_job_context(),
                ctx.client,
                voice_session_id=ctx.voice_session_id,
                channel=ctx.channel,
            )

        return EndCallTool(
            extra_description=END_CALL_EXTRA_DESCRIPTION,
            end_instructions=END_CALL_CLOSING,
            delete_room=False,
            ignore_on_enter=True,
            on_tool_called=_record_end,
            on_tool_completed=_hang_up_after_goodbye,
        )

    def _build_transfer_subagent_tool(self) -> Any:
        ctx = self._ctx

        @function_tool(name=TOOL_TRANSFER_SUBAGENT)
        async def transfer_to_subagent(
            run_context: RunContext, name: str
        ) -> dict[str, Any]:
            """Hand the conversation to a named specialist sub-agent.

            Args:
                name: The configured sub-agent name to transfer to.
            """

            result = await ctx.client.run_voice_tool(
                voice_session_id=ctx.voice_session_id,
                tool_name=TOOL_TRANSFER_SUBAGENT,
                idempotency_key=idempotency_key("subagent"),
                payload={"name": name},
            )
            if not isinstance(result, dict):
                return result

            sub = find_sub_agent(ctx, str(result.get("sub_agent") or name))
            if result.get("status") != "transferred" or sub is None:
                return result

            # Same agent, new scope: the sub-agent's prompt, tools and knowledge.
            ctx.scope.sub_agent = sub.name
            agent = getattr(run_context.session, "current_agent", None)
            await apply_scope(ctx, agent)

            return {
                "status": "transferred",
                "sub_agent": sub.name,
                "message": result.get("message")
                or f"Now handling as sub-agent '{sub.name}'.",
            }

        return transfer_to_subagent

    def _build_integration_tool(self, spec: dict) -> Any:
        ctx = self._ctx
        tool_name = spec["name"]

        # The tool is defined outside this code, so the model gets its own JSON
        # schema. The platform validates the arguments again before running it.
        async def integration_tool(
            raw_arguments: dict[str, object], context: RunContext
        ) -> dict[str, Any]:
            return await ctx.client.run_voice_tool(
                voice_session_id=ctx.voice_session_id,
                tool_name=tool_name,
                idempotency_key=idempotency_key(f"int-{tool_name}"),
                payload=dict(raw_arguments),
            )

        return function_tool(
            integration_tool,
            raw_schema={
                "name": tool_name,
                "description": spec["description"],
                "parameters": spec["parameters"],
            },
        )

    def _build_verify_identity_tool(self) -> Any:
        ctx = self._ctx

        @function_tool(name="verify_caller_identity")
        async def verify_caller_identity(
            run_context: RunContext, factor: str = ""
        ) -> dict[str, Any]:
            """Verify the caller's identity before accessing account data.

            Call this before any tool that reads account or transaction data.
            The platform decides whether the factor is correct; never assume
            verification succeeded. Call it without a factor to begin: the result
            says whether a code was texted or what to ask the caller for. Then call
            it again, only with what the caller said.
            A code typed on the keypad is checked for you: never call this for
            it, and wait to be told the result.

            Args:
                factor: The one-time code or customer number the caller gave.
                    Leave it out to begin.
            """

            result = await ctx.client.verify_identity(
                voice_session_id=ctx.voice_session_id,
                factor=factor,
                idempotency_key=idempotency_key("verify"),
            )
            if result.get("status") == "verified":
                ctx.scope.verified = True
                agent = getattr(run_context.session, "current_agent", None)
                await apply_scope(ctx, agent)

            return result

        return verify_caller_identity

    def _build_get_support_case_tool(self) -> Any:
        ctx = self._ctx

        @function_tool(name="get_support_case")
        async def get_support_case(
            run_context: RunContext, reference: str
        ) -> dict[str, Any]:
            """Retrieve an existing support case by its reference.

            Args:
                reference: The support case reference to look up.
            """

            return await ctx.client.support_case(
                voice_session_id=ctx.voice_session_id,
                reference=reference,
                idempotency_key=idempotency_key("case-get"),
            )

        return get_support_case

    def _build_handoff_tool(self) -> Any:
        ctx = self._ctx
        escalation = ctx.config.escalation_config
        handoff_message = (
            escalation.handoff_message
            if escalation and escalation.handoff_message
            else "Please hold while I connect you with a colleague."
        )

        busy_message = (
            "I'm sorry, all our specialists are busy right now. "
            "Please try again shortly."
        )
        transfer_number = escalation.call_transfer_number if escalation else None

        offer_ticket = (
            "Offer to raise a ticket so the team follows up, and raise it if they "
            "agree. "
            if TOOL_RAISE_TICKET in self._allowed
            else ""
        )

        @function_tool(name="request_human_handoff")
        async def request_human_handoff(
            run_context: RunContext, reason: str = ""
        ) -> str:
            """Transfer the caller to a human colleague.

            Args:
                reason: A short summary of why the caller needs a human.
            """

            # A configured transfer number is the human destination: move the
            # caller there with SIP REFER first. Reserving a Kora agent before
            # that would leave the reservation offered to nobody.
            if transfer_number and FunctionToolsBuilder._phone_caller() is not None:
                await run_context.session.say(
                    handoff_message, allow_interruptions=False
                )

                if await FunctionToolsBuilder._sip_transfer(
                    run_context, transfer_number
                ):
                    await FunctionToolsBuilder._record_transfer(
                        ctx, transfer_number, reason
                    )
                    return f"Transferred the caller to {transfer_number}."

                logger.warning("Transfer failed; falling back to the human queue")

            result = await ctx.client.request_handoff(
                voice_session_id=ctx.voice_session_id, reason=reason
            )
            status = str(result.get("status", ""))

            ctx.handoff.reserved = status == "AGENT_RESERVED"

            # Speak the bridge only after a human is reserved.
            if status != "AGENT_RESERVED":
                fallback = str(result.get("fallback_message") or busy_message)
                await run_context.session.say(fallback, allow_interruptions=False)

                return (
                    "No human agent was available, and the caller has been told "
                    f"that everyone is busy. {offer_ticket}Now tell them what "
                    "happens next: what "
                    "your instructions promise when no one is free, or otherwise "
                    "that they can ask for a call back or try again later."
                )

            await run_context.session.say(handoff_message, allow_interruptions=False)
            return "A human agent has been offered the call; the caller is queued."

        return request_human_handoff

    @staticmethod
    async def _record_transfer(
        ctx: VoiceAgentContext, transfer_number: str, reason: str
    ) -> None:
        try:
            await ctx.client.record_event(
                voice_session_id=ctx.voice_session_id,
                event_type=CALL_TRANSFERRED,
                source_event_id=idempotency_key("transfer"),
                payload={"to": transfer_number, "reason": reason},
            )
        except Exception:  # noqa: BLE001 - the caller is already transferred
            logger.exception("Could not record the transfer")

    @staticmethod
    async def _sip_transfer(run_context: RunContext, transfer_number: str) -> bool:
        """Cold transfer (SIP REFER) of the caller to ``transfer_number``.

        See LiveKit's "Call forwarding" guide: the provider must allow REFER,
        and the caller leaves the room once the destination answers.
        """

        from livekit import api

        try:
            job_ctx = get_job_context()
            room_name = job_ctx.room.name
            sip_identity = FunctionToolsBuilder._find_sip_participant(job_ctx)
            if sip_identity is None:
                logger.warning(
                    "No SIP participant found to transfer in room %s", room_name
                )
                return False

            transfer_to = transfer_number
            if not transfer_to.startswith(("tel:", "sip:")):
                transfer_to = f"tel:{transfer_to}"

            await job_ctx.api.sip.transfer_sip_participant(
                api.TransferSIPParticipantRequest(  # type: ignore[attr-defined]
                    room_name=room_name,
                    participant_identity=sip_identity,
                    transfer_to=transfer_to,
                    play_dialtone=True,
                )
            )

            return True
        except Exception as exc:
            status = getattr(exc, "sip_status_code", None)
            logger.exception(
                "SIP transfer to %s failed (SIP status %s)", transfer_number, status
            )
            return False

    @staticmethod
    def _phone_caller() -> str | None:
        try:
            return FunctionToolsBuilder._find_sip_participant(get_job_context())
        except RuntimeError:  # not inside a job (tests, text mode)
            return None

    @staticmethod
    def _find_sip_participant(job_ctx: Any) -> str | None:
        """The phone caller, if there is one.

        Never falls back to another participant: in a browser simulation that
        would be the designer, who cannot be moved to a phone number.
        """

        from livekit import rtc

        sip_kind = getattr(rtc.ParticipantKind, "PARTICIPANT_KIND_SIP", None)
        for participant in job_ctx.room.remote_participants.values():
            identity = participant.identity or ""

            if sip_kind is not None and getattr(participant, "kind", None) == sip_kind:
                return identity
            if identity.startswith("sip_"):
                return identity

        return None
