"""A voice agent's live tools, for a written conversation."""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from apps.customers.services.memory import LOOK_UP_SPEC, LOOK_UP_TOOL, remembers
from apps.messaging.models import TextAgentTurn
from apps.messaging.services.text_agent import people
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.background import background_after_check
from apps.voice_agents.services.testing.text_tools import (
    CLOSING_WORDS,
    TextToolbox,
    load_toolbox,
)
from apps.voice_agents.tools import complete_workflow_agent, execute_voice_tool

_HANDED_OVER = (
    "A colleague has been asked to join and will reply in this conversation. "
    "Tell the customer so in one short message. Do not ask them anything else."
)
_NOBODY_FREE = (
    "Nobody is free right now. The customer keeps their place and a colleague will "
    "reply here when one is free. Say this honestly without promising a time, and "
    "offer to keep helping meanwhile{ticket}."
)
_NO_TEAM = (
    "The conversation could not be passed to a person. Apologise and offer to keep "
    "helping{ticket}."
)
_OR_TICKET = " or to raise a ticket"

# Results worded for a call, in words that suit writing.
_MESSAGES = {
    ("verify_caller_identity", "not_recognised"): (
        "This customer's number is not linked to a customer record, so their code "
        "could not be checked. Do not ask for the code again. Tell them you can't "
        "find an account linked to this number, and offer a colleague."
    ),
    ("verify_caller_identity", "unavailable"): (
        "Identity checks are not working right now, so the code was not checked. It "
        "was not a wrong code. Do not ask for it again. Apologise, and offer a "
        "colleague or help with general questions."
    ),
    ("raise_ticket", "raised"): (
        "Give the customer the reference in digits and say the team will follow up. "
        "Do not promise a time unless your instructions give one."
    ),
    ("raise_ticket", "already_raised"): (
        "This conversation already has this ticket. Give the customer its reference "
        "in digits."
    ),
}


@dataclass(kw_only=True)
class LiveToolbox(TextToolbox):
    """Runs every tool for real, through the same checks as a call.

    Each result is saved on the turn as it arrives. A retried turn starts from
    those results, so nothing is done twice.
    """

    session: VoiceSession
    turn: TextAgentTurn
    # Added to a specialist's prompt when it takes over.
    section: str = ""
    waiting: bool = False
    # The workflow took the conversation back.
    left_to_workflow: bool = False
    rows: list[dict] = field(default_factory=list)

    @property
    def platform_names(self) -> list[str]:
        names = super().platform_names
        can_know = "verify_caller_identity" in names or self.session.knows_customer()
        if can_know and remembers(self.config):
            names.append(LOOK_UP_TOOL)

        return names

    async def call(self, name: str, args: dict | None) -> dict:
        args = args or {}

        if name not in self.available():
            return {"status": "blocked", "error": "tool_not_available"}

        if name == "end_interaction":
            result = await self._say_goodbye()
        else:
            result = await self._run(name, args)

        await self._save(name, args, result)
        return result

    async def _run(self, name: str, args: dict) -> dict:
        """Run a tool in a written conversation, through the same code as calls.

        A handoff, a move to a specialist or a passed identity check also changes what
        the agent may do next. Known results get wording that suits writing.
        """

        key = self._key(name, args)
        payload: dict[str, Any] = dict(args)

        if name in self.integration_names:
            payload["idempotency_key"] = key
        if name == "search_approved_knowledge":
            payload["sub_agent"] = self.sub_agent

        done = await execute_voice_tool(
            session=self.session, tool_name=name, idempotency_key=key, payload=payload
        )
        if done.status != "succeeded":
            return {"status": done.status, **done.output}

        output = dict(done.output)

        if name == "request_human_handoff":
            return await self._handed_over(output, str(args.get("reason") or ""))

        if name == "transfer_to_subagent":
            self.move_to(output)
            return {"status": "transferred", "sub_agent": self.sub_agent}

        if name == "verify_caller_identity" and output.get("status") == "verified":
            self.verified = True
            background = await background_after_check(session_id=self.session.pk)
            if background:
                output["background"] = background

        wording = _MESSAGES.get((name, str(output.get("status") or "")))
        return {**output, "message": wording} if wording else output

    def move_to(self, composed: dict) -> None:
        self.sub_agent = composed["sub_agent"]
        self.system_prompt = f"{composed['system_prompt_text']}\n\n{self.section}"

    async def _handed_over(self, output: dict, reason: str) -> dict:
        status = output.get("status")
        if status in {people.RESERVED, people.NOBODY_FREE}:
            self.left_to_workflow = bool(self.session.workflow_run_id)

        ticket = _OR_TICKET if "raise_ticket" in self.available() else ""

        if status == people.RESERVED:
            self.handoff = self.ended = True
            await people.set_waiting(self.session.interaction_id, False)
            return {"status": "handed_over", "message": _HANDED_OVER}

        if status == people.NOBODY_FREE:
            self.waiting = True
            await people.set_waiting(self.session.interaction_id, True, reason=reason)
            return {
                "status": "nobody_free",
                "message": _NOBODY_FREE.format(ticket=ticket),
            }

        return {"status": "not_possible", "message": _NO_TEAM.format(ticket=ticket)}

    async def _say_goodbye(self) -> dict:
        """The conversation closes a little later, in case they write again."""

        self.ended = True
        if self.session.workflow_run_id:
            await complete_workflow_agent(
                session=self.session, exit_reason="end_interaction"
            )
            self.left_to_workflow = True

        return {"status": "ending", "message": CLOSING_WORDS}

    def _key(self, name: str, args: dict) -> str:
        encoded = json.dumps(args, sort_keys=True, default=str).encode()
        return f"text:{self.turn.pk}:{name}:{hashlib.sha256(encoded).hexdigest()[:32]}"

    async def _save(self, name: str, args: dict, result: dict) -> None:
        self.rows.append(
            {
                "role": "tool",
                "name": name,
                "input": args,
                "output": result,
                "id": f"call_{len(self.rows)}_{self.turn.pk.hex[:12]}",
            }
        )

        self.turn.tool_rows = self.rows
        await self.turn.asave(update_fields=["tool_rows", "updated_at"])


async def load_live_toolbox(
    *,
    session: VoiceSession,
    turn: TextAgentTurn,
    config: dict,
    section: str,
    waiting: bool,
) -> LiveToolbox:
    base = await load_toolbox(organisation_id=session.organisation_id, config=config)
    return LiveToolbox(
        organisation_id=base.organisation_id,
        config=config,
        integration_specs=base.integration_specs,
        organisation_specs=[*base.organisation_specs, LOOK_UP_SPEC],
        verified_only=base.verified_only,
        verified=session.knows_customer(),
        by_number=session.knows_customer() and not session.is_verified(),
        proof_only=base.proof_only,
        identity_method=session.identity_method,
        session=session,
        turn=turn,
        section=section,
        waiting=waiting,
        rows=list(turn.tool_rows or []),
    )
