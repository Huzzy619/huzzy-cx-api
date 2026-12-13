"""Tools for text-mode agent tests: the chat test and suite runs.

A live call runs tools through the worker and ``apps.voice_agents.tools``.
A text test has no call, no caller ID and no interaction, so this module gives
the model the same tools with the closest safe behaviour:

- ``search_approved_knowledge`` searches the agent's real knowledge sources.
- Integration tools go through ``run_tool_for_test``: read tools call the real
  API with the live checks; write, high-risk and verified-caller tools are
  checked but never sent.
- ``transfer_to_subagent`` switches to the sub-agent's prompt, as a call does.
- Verification, handoff, support cases and ending are simulated, and every
  simulated result says so, so the model has no reason to invent details.
"""

import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from apps.common.db import release_db_connection
from apps.common.exceptions import KoraError

logger = logging.getLogger(__name__)

# Tool rounds in one turn. A support turn can chain transfer, lookup,
# verification and a write, one per round.
MAX_TOOL_LOOPS = 6
_LIMIT_REACHED = {
    "status": "skipped",
    "message": (
        "Tool limit reached for this turn. Answer the caller now with what you have."
    ),
}

_QUERY = {"type": "string", "description": "A descriptive search phrase."}

# What the model sees for each platform tool. Kept in step with the worker's
# function tools (voice_worker/builders/tools).
PLATFORM_TOOLS: dict[str, dict[str, Any]] = {
    "search_approved_knowledge": {
        "description": (
            "Search the organisation's approved knowledge base for product, "
            "policy or troubleshooting questions. Prefer this over guessing."
        ),
        "parameters": {
            "type": "object",
            "properties": {"query": _QUERY},
            "required": ["query"],
        },
    },
    "verify_caller_identity": {
        "description": "Verify the caller's identity before account help.",
        "parameters": {
            "type": "object",
            "properties": {
                "factor": {"type": "string", "description": "What the caller gave."},
                "method": {"type": "string", "description": "Usually 'factor'."},
            },
        },
    },
    "get_support_case": {
        "description": "Look up the caller's support case by its reference.",
        "parameters": {
            "type": "object",
            "properties": {"reference": {"type": "string"}},
            "required": ["reference"],
        },
    },
    "request_human_handoff": {
        "description": "Hand the conversation to a human agent.",
        "parameters": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
        },
    },
    "end_interaction": {
        "description": "End the conversation when the caller is done.",
        "parameters": {"type": "object", "properties": {}},
    },
    "transfer_to_subagent": {
        "description": "Transfer to a specialist sub-agent, by name.",
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    "switch_language": {
        "description": "Switch the language you listen and speak in.",
        "parameters": {
            "type": "object",
            "properties": {
                "language": {
                    "type": "string",
                    "description": 'Language code, for example "fr" or "yo".',
                }
            },
            "required": ["language"],
        },
    },
}

_SIMULATED_VERIFY = (
    "Test run: verification passed (simulated; a live call checks the "
    "caller's number and code). Continue as with a verified caller."
)
_SIMULATED_HANDOFF = (
    "Test run: the handoff is accepted. In a live call the caller now joins "
    "the human queue, so tell them you are connecting them, as you would live."
)
_NO_CASES = (
    "Test run: no caller is linked, so support cases cannot be looked up. Say "
    "you could not find it; do not invent its status."
)


# A sub-agent can always end the conversation or hand over again.
_ALWAYS_AVAILABLE = frozenset(
    {"transfer_to_subagent", "end_interaction", "switch_language"}
)


@dataclass
class TextToolbox:
    """The tools one text test may call, and what they have done so far.

    Mirrors a live call's scope (voice_worker/builders/agent/scope.py): tools
    that need a verified caller are hidden until verification, and a sub-agent
    with its own tool list sees only those tools.
    """

    organisation_id: Any
    config: dict
    integration_specs: list[dict] = field(default_factory=list)
    # Integration tools that need a verified caller (tools_needing_verified).
    verified_only: set[str] = field(default_factory=set)
    verified: bool = False
    handoff: bool = False
    ended: bool = False
    system_prompt: str | None = None  # set when a sub-agent takes over
    sub_agent: str = ""
    # With a caller number the test verifies for real, through the same
    # identity provider as a call, and can then read that customer's cases.
    caller_number: str = ""
    customer_id: str = ""

    @property
    def platform_names(self) -> list[str]:
        names = [n for n in self.config.get("tools") or [] if n in PLATFORM_TOOLS]
        # As on a call, transfer is offered whenever sub-agents exist.
        if self.config.get("sub_agents") and "transfer_to_subagent" not in names:
            names.append("transfer_to_subagent")
        return names

    @property
    def integration_names(self) -> set[str]:
        return {spec["name"] for spec in self.integration_specs}

    def available(self) -> list[str]:
        """Tool names the model may use now."""
        from apps.voice_agents.schemas import VERIFICATION_REQUIRED_TOOLS
        from apps.voice_agents.tools import find_sub_agent

        names = self.platform_names + [s["name"] for s in self.integration_specs]
        if not self.verified:
            hidden = VERIFICATION_REQUIRED_TOOLS | self.verified_only
            names = [n for n in names if n not in hidden]
        sub = find_sub_agent(self.config, self.sub_agent)
        if sub and sub.get("tools"):
            wanted = set(sub["tools"]) | _ALWAYS_AVAILABLE
            names = [n for n in names if n in wanted]
        return names

    def specs(self) -> list[dict]:
        """Tool definitions in the OpenAI function format."""

        allowed = set(self.available())
        out = [
            {"type": "function", "function": {"name": name, **PLATFORM_TOOLS[name]}}
            for name in self.platform_names
            if name in allowed
        ]
        return out + [
            {"type": "function", "function": s}
            for s in self.integration_specs
            if s["name"] in allowed
        ]

    async def call(self, name: str, args: dict | None) -> dict:
        args = args or {}
        if name not in self.available():
            return {"status": "blocked", "error": "tool_not_available"}
        try:
            if name in self.integration_names:
                from apps.integrations.services.execute import run_tool_for_test

                return await run_tool_for_test(
                    organisation_id=self.organisation_id,
                    tool_name=name,
                    parameters=args,
                    customer_verified=self.verified,
                )
            return await getattr(self, f"_{name}")(args)
        except KoraError as exc:
            return {"status": "failed", "error": exc.message}
        except Exception:  # noqa: BLE001 - a broken tool must not end the test
            logger.exception("Text-test tool %s failed", name)
            return {"status": "failed", "error": "The tool failed."}

    async def _search_approved_knowledge(self, args: dict) -> dict:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"query": "", "matches": []}
        from apps.organisations.models import Organisation
        from apps.voice_agents.providers import get_knowledge_provider
        from apps.voice_agents.tools import knowledge_sources_for

        organisation = await Organisation.objects.aget(pk=self.organisation_id)
        source_ids = knowledge_sources_for(self.config, self.sub_agent)
        matches = await get_knowledge_provider().search(
            organisation=organisation,
            query=query,
            limit=3,
            source_ids=source_ids or None,
        )
        return {
            "query": query,
            "matches": [
                {"title": m.title, "snippet": m.snippet, "source_id": m.source_id}
                for m in matches
            ],
        }

    async def _verify_caller_identity(self, args: dict) -> dict:
        if not self.caller_number:
            self.verified = True
            return {
                "status": "verified",
                "simulated": True,
                "message": _SIMULATED_VERIFY,
            }
        from apps.organisations.models import Organisation
        from apps.voice_agents.providers import get_identity_provider
        from apps.voice_agents.services.session_verification import (
            CUSTOMER_NOT_FOUND,
            NOT_RECOGNISED,
        )
        from apps.voice_agents.tools import CALLER_NOT_RECOGNISED_MESSAGE

        organisation = await Organisation.objects.aget(pk=self.organisation_id)
        outcome = await get_identity_provider().verify_caller(
            organisation=organisation,
            phone_number=self.caller_number,
            factor=str(args.get("factor") or ""),
        )
        if outcome.reason == CUSTOMER_NOT_FOUND:
            return {
                "status": NOT_RECOGNISED,
                "message": CALLER_NOT_RECOGNISED_MESSAGE,
            }
        if not outcome.verified or outcome.customer is None:
            return {
                "status": "failed",
                "message": "I couldn't verify those details.",
            }
        self.verified = True
        self.customer_id = str(outcome.customer.pk)
        return {
            "status": "verified",
            "customer_id": self.customer_id,
            "message": "Identity verified.",
        }

    async def _get_support_case(self, args: dict) -> dict:
        if not self.customer_id:
            return {"found": False, "simulated": True, "message": _NO_CASES}
        from apps.integrations.models import SupportCase

        case = await SupportCase.objects.filter(
            organisation_id=self.organisation_id,
            customer_id=self.customer_id,
            reference=str(args.get("reference") or "").strip(),
        ).afirst()
        if case is None:
            return {"found": False}
        return {
            "found": True,
            "reference": case.reference,
            "subject": case.subject,
            "status": case.status,
        }

    async def _request_human_handoff(self, args: dict) -> dict:
        self.handoff = True
        self.ended = True
        return {
            "status": "handoff_requested",
            "simulated": True,
            "message": _SIMULATED_HANDOFF,
        }

    async def _switch_language(self, args: dict) -> dict:
        # Text has no speech providers to retune; the reply language follows.
        language = str(args.get("language") or "").strip()
        return {"status": "switched", "language": language, "simulated": True}

    async def _end_interaction(self, args: dict) -> dict:
        self.ended = True
        return {"status": "ended", "simulated": True}

    async def _transfer_to_subagent(self, args: dict) -> dict:
        from apps.voice_agents.tools import compose_subagent

        result = compose_subagent(self.config, str(args.get("name") or ""))
        self.system_prompt = result["system_prompt_text"]
        self.sub_agent = result["sub_agent"]
        return {"status": "transferred", "sub_agent": result["sub_agent"]}


@dataclass
class AgentTurn:
    reply: str
    tool_rows: list[dict]


async def load_toolbox(*, organisation_id, config: dict) -> TextToolbox:
    """A toolbox for this agent config, with its bound integration tools."""
    from apps.voice_agents.services.tool_specs import (
        integration_tool_specs,
        integration_verified_only,
    )

    names = [str(n) for n in config.get("integration_tools") or []]
    specs = await integration_tool_specs(organisation_id=organisation_id, names=names)
    verified_only = await integration_verified_only(
        organisation_id=organisation_id, names=names
    )
    return TextToolbox(
        organisation_id=organisation_id,
        config=config,
        integration_specs=specs,
        verified_only=verified_only,
    )


async def agent_turn(model, history: list[dict], toolbox: TextToolbox) -> AgentTurn:
    """Let the agent answer the last caller line, running tools as it asks.

    ``model`` is not bound to tools: they are bound each round from the
    toolbox, so tools unlocked by verification or a sub-agent transfer can be
    used straight away, as on a call. ``history`` is the model's view (system
    first) and is extended in place. ``tool_rows`` are for transcripts:
    ``{"role": "tool", "name", "input", "output", "id"}``.
    """

    rows: list[dict] = []

    async def ask():
        # Tools may have read the database; the model wait must not hold a
        # pooled connection (the next query borrows one again).
        await release_db_connection()
        return await model.bind_tools(toolbox.specs()).ainvoke(history)

    reply = await ask()
    for _ in range(MAX_TOOL_LOOPS):
        if not reply.tool_calls:
            break
        calls = _with_ids(reply.tool_calls)
        history.append(
            {"role": "assistant", "content": reply.content, "tool_calls": calls}
        )
        for call in calls:
            name = call["name"]
            result = await toolbox.call(name, call.get("args"))
            rows.append(
                {
                    "role": "tool",
                    "name": name,
                    "input": call.get("args") or {},
                    "output": result,
                    "id": call["id"],
                }
            )
            history.append(_tool_message(call["id"], result))
        if toolbox.system_prompt and history and history[0].get("role") == "system":
            history[0] = {"role": "system", "content": toolbox.system_prompt}
        reply = await ask()
    if reply.tool_calls:
        # Out of rounds: every call still needs a result, then one last answer.
        calls = _with_ids(reply.tool_calls)
        history.append(
            {"role": "assistant", "content": reply.content, "tool_calls": calls}
        )
        history.extend(_tool_message(call["id"], _LIMIT_REACHED) for call in calls)
        reply = await ask()
    return AgentTurn(reply=reply.content or "", tool_rows=rows)


def _with_ids(tool_calls: list[dict]) -> list[dict]:
    return [
        {**call, "id": call.get("id") or f"call_{uuid.uuid4().hex[:12]}"}
        for call in tool_calls
    ]


def _tool_message(call_id: str, result: dict) -> dict:
    return {
        "role": "tool",
        "content": json.dumps(result, default=str),
        "tool_call_id": call_id,
    }
