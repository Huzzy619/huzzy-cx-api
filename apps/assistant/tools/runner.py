"""Run the model's tool calls (ASK-ARCH-21, 22; ASK-SEC-12).

Each call is checked against the tools the run offered, its arguments are
validated, and it runs with the user's identity from the run, never the
model's. Calls in one round run together, each with a timeout; the run as a
whole has a budget of tool time. Every result is redacted before the model
sees it, and every call is logged on the run.

While a tool runs, the client gets ``kora.tool_status`` events with a plain
label for the status line ("Checking analytics…"). When it has run, a
``kora.provenance`` event says what was looked up, for "How I got this".
"""

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from django.http import Http404
from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.messages import ToolCall, ToolMessage
from langchain_core.runnables import RunnableConfig
from ninja.errors import HttpError
from pydantic import ValidationError

from apps.assistant.run_context import RunContext
from apps.assistant.tools import provenance
from apps.assistant.tools.redaction import redact_result
from apps.assistant.tools.registry import Permitted
from apps.assistant.tools.spec import ToolContext
from apps.common.exceptions import KoraError, NotFoundError, PermissionDeniedError

logger = logging.getLogger(__name__)

TOOL_STATUS_EVENT = "kora.tool_status"
TOOL_TIMEOUT_SECONDS = 20
# Tool time a run may spend in all (ASK-QA-41).
RUN_TOOL_BUDGET_SECONDS = 60
# Longest result the model is given, in characters.
RESULT_LIMIT = 12_000


def args_hash(args: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(args, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]


def row_count(data: Any) -> int | None:
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return len(data["items"])

    return None


def error_message(error: BaseException) -> str:
    """What the model is told when a tool fails, in words it can pass on."""

    if isinstance(error, Http404 | NotFoundError):
        return "Not found, or not something this user can see."
    if isinstance(error, PermissionDeniedError):
        return "This user isn't allowed to see that."

    if isinstance(error, HttpError):
        if error.status_code == 403:
            return "This user isn't allowed to see that."
        return str(error)

    if isinstance(error, KoraError):
        return error.message
    if isinstance(error, TimeoutError):
        return "The lookup took too long. Say so; don't guess."

    return "The lookup failed. Say so; don't guess."


def _json_default(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def jsonable(data: Any) -> Any:
    """``data`` as plain JSON values; dates and times in ISO form."""

    return json.loads(json.dumps(data, default=_json_default))


def for_model(data: Any, permitted: Permitted) -> str:
    body: dict[str, Any] = {"data": data}

    if permitted.scope.value == "own":
        body["visible_to_user"] = "only their own records"

    text = json.dumps(body, default=str)
    if len(text) > RESULT_LIMIT:
        text = text[:RESULT_LIMIT] + ' … [cut: ask a narrower question]"'

    return text


async def _status(
    call: ToolCall, permitted: Permitted, status: str, config: RunnableConfig
) -> None:
    await adispatch_custom_event(
        TOOL_STATUS_EVENT,
        {
            "id": call["id"],
            "tool": permitted.spec.name,
            "label": permitted.spec.label,
            "status": status,
        },
        config=config,
    )


@dataclass
class ToolRun:
    """One call's outcome: the message for the model and, when the call
    worked, the redacted data, its arguments and where it came from."""

    message: ToolMessage
    data: Any = None
    args: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return self.provenance is not None


async def run_call(
    call: ToolCall,
    offered: dict[str, Permitted],
    run: RunContext,
    config: RunnableConfig,
) -> ToolRun:
    """Run one call and log it on the run."""

    permitted = offered.get(call["name"])
    if permitted is None:
        return ToolRun(
            ToolMessage(
                content=f"There is no tool named {call['name']} for this user.",
                tool_call_id=call["id"],
            )
        )

    spec = permitted.spec

    if run.tool_seconds >= RUN_TOOL_BUDGET_SECONDS:
        return ToolRun(
            ToolMessage(
                content="The time for lookups in this answer is used up. Answer "
                "with what you have, and say what you couldn't check.",
                tool_call_id=call["id"],
            )
        )

    outcome = ToolRun(ToolMessage(content="", tool_call_id=call["id"], name=spec.name))

    entry: dict[str, Any] = {
        "tool": spec.name,
        "args_hash": args_hash(call["args"]),
        "scope": permitted.scope.value,
    }

    started = time.monotonic()
    await _status(call, permitted, "running", config)

    try:
        args = spec.args_model.model_validate(call["args"])
        context = ToolContext(run.principal, permitted.scope, run.timezone)
        data = await asyncio.wait_for(
            spec.function(context, args), timeout=TOOL_TIMEOUT_SECONDS
        )
        redacted = redact_result(data)
        content = for_model(redacted.value, permitted)
        rows = row_count(redacted.value)
        entry |= {
            "status": "ok",
            "rows": rows,
            "masked": redacted.masked,
            "removed": redacted.removed,
        }

        outcome.data = jsonable(redacted.value)
        outcome.args = args.model_dump(mode="json")
        outcome.provenance = provenance.entry(
            call_id=call["id"] or "",
            spec=spec,
            scope=permitted.scope,
            args=args,
            rows=rows,
            tz=run.timezone,
        )

        await _status(call, permitted, "done", config)
        await adispatch_custom_event(
            provenance.PROVENANCE_EVENT, outcome.provenance, config=config
        )
    except ValidationError as error:
        content = f"Invalid arguments: {error.errors(include_url=False)}"
        entry["status"] = "invalid_args"
        await _status(call, permitted, "failed", config)
    except Exception as error:
        if not isinstance(error, Http404 | HttpError | KoraError | TimeoutError):
            logger.exception("Ask Kora tool failed", extra={"tool": spec.name})

        content = error_message(error)
        entry["status"] = "error"
        await _status(call, permitted, "failed", config)

    elapsed = time.monotonic() - started
    run.tool_seconds += elapsed
    entry["ms"] = int(elapsed * 1000)
    run.tool_calls.append(entry)
    outcome.message.content = content

    return outcome


async def run_calls(
    calls: list[ToolCall],
    offered: dict[str, Permitted],
    run: RunContext,
    config: RunnableConfig,
) -> list[ToolRun]:
    """Run one round of calls together, results in call order."""

    return list(
        await asyncio.gather(*(run_call(call, offered, run, config) for call in calls))
    )
