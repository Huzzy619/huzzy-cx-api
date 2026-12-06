"""LiveKit function tools backed by the Kora CX platform.

Only tools present in the platform allow-list (``config.tools``) are exposed,
so the model can never call a capability the platform did not authorise. Every
handler is a thin wrapper over :class:`KoraClient`; policy, identity
verification and idempotency are enforced server-side.
"""

import inspect
import logging
from typing import Any

from livekit.agents import RunContext, function_tool, get_job_context
from livekit.agents.beta.tools import EndCallTool

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools.idempotency import idempotency_key
from voice_worker.builders.tools.knowledge_base import build_knowledge_tool
from voice_worker.call.hangup import WHATSAPP, hang_up
from voice_worker.call.verification import unlock_verified_tools
from voice_worker.config.constants import (
    TOOL_END_INTERACTION,
    TOOL_GET_SUPPORT_CASE,
    TOOL_HANDOFF,
    TOOL_KNOWLEDGE,
    TOOL_VERIFY_IDENTITY,
)

logger = logging.getLogger(__name__)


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
        if "transfer_to_subagent" in self._allowed:
            tools.append(self._build_transfer_subagent_tool())
        bound = set(self._ctx.config.integration_tools)
        for spec in self._ctx.integration_tool_specs:
            if spec["name"] in bound and spec["name"] in self._allowed:
                tools.append(self._build_integration_tool(spec))
        return tools

    def _build_end_call_tool(self) -> Any:
        ctx = self._ctx
        if ctx.channel != WHATSAPP:
            return EndCallTool(delete_room=True)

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

        return EndCallTool(delete_room=False, on_tool_completed=_hang_up_after_goodbye)

    def _build_transfer_subagent_tool(self) -> Any:
        ctx = self._ctx

        @function_tool(name="transfer_to_subagent")
        async def transfer_to_subagent(
            run_context: RunContext, name: str
        ) -> dict[str, Any]:
            """Hand the conversation to a named specialist sub-agent.

            Args:
                name: The configured sub-agent name to transfer to.
            """
            result = await ctx.client.run_voice_tool(
                voice_session_id=ctx.voice_session_id,
                tool_name="transfer_to_subagent",
                idempotency_key=idempotency_key("subagent"),
                payload={"name": name},
            )
            if not isinstance(result, dict):
                return result

            mode = (ctx.config.mode or "voice").lower()
            new_prompt = (
                result.get("system_prompt_audio")
                if mode != "text"
                else result.get("system_prompt_text")
            ) or result.get("system_prompt")
            if new_prompt:
                session = getattr(run_context, "session", None)
                target = None
                if session is not None:
                    target = getattr(session, "current_agent", None) or getattr(
                        session, "agent", None
                    )
                updater = getattr(target, "update_instructions", None)
                if callable(updater):
                    try:
                        updated = updater(str(new_prompt))
                        if inspect.isawaitable(updated):
                            await updated
                    except Exception:  # noqa: BLE001
                        logger.exception(
                            "Failed to update instructions after sub-agent transfer"
                        )
            return {
                "status": result.get("status", "transferred"),
                "sub_agent": result.get("sub_agent") or name,
                "message": result.get("message")
                or f"Now handling as sub-agent '{name}'.",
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
            run_context: RunContext, factor: str
        ) -> dict[str, Any]:
            """Verify the caller's identity before accessing account data.

            Call this before any tool that reads account or transaction data.
            The platform decides whether the factor is correct; never assume
            verification succeeded.

            Args:
                factor: The verification factor the caller provided, such as
                    the last four digits of their account or a one-time code.
            """
            result = await ctx.client.verify_identity(
                voice_session_id=ctx.voice_session_id,
                factor=factor,
                idempotency_key=idempotency_key("verify"),
            )
            if result.get("status") == "verified":
                names = ctx.verified_tools or tuple(ctx.config.tools)
                tools = FunctionToolsBuilder(ctx, allowed=names).build()
                agent = getattr(run_context.session, "current_agent", None)
                await unlock_verified_tools(agent, tools)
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

        @function_tool(name="request_human_handoff")
        async def request_human_handoff(
            run_context: RunContext, reason: str = ""
        ) -> str:
            """Transfer the caller to a human colleague.

            Args:
                reason: A short summary of why the caller needs a human.
            """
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
                    "No human agent was available. The caller was informed and "
                    "offered a follow-up."
                )

            if transfer_number:
                transferred = await FunctionToolsBuilder._sip_transfer(
                    run_context, transfer_number
                )
                if transferred:
                    if handoff_message:
                        await run_context.session.say(
                            handoff_message, allow_interruptions=False
                        )
                    return f"Transferred the caller to {transfer_number}."

            await run_context.session.say(handoff_message, allow_interruptions=False)
            return "A human agent has been offered the call; the caller is queued."

        return request_human_handoff

    @staticmethod
    async def _sip_transfer(run_context: RunContext, transfer_number: str) -> bool:
        try:
            from livekit import api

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
        except Exception:
            logger.exception("SIP transfer to %s failed", transfer_number)
            return False

    @staticmethod
    def _find_sip_participant(job_ctx: Any) -> str | None:
        fallback: str | None = None
        for participant in job_ctx.room.remote_participants.values():
            identity = participant.identity or ""
            is_sip_like = (
                identity.startswith("sip_")
                or identity.startswith("+")
                or identity.isdigit()
            )
            if is_sip_like:
                return identity
            if identity and fallback is None:
                fallback = identity
        return fallback
