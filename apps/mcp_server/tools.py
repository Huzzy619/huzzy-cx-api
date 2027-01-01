"""Ask Kora's tools, offered to connected AI apps through FastMCP.

The tools themselves live in ``apps/assistant/tools``. This turns each into a
FastMCP tool that runs as the person who connected the app.
"""

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

from django.conf import settings
from django.http import Http404
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AuthContext
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.providers import Provider
from fastmcp.tools import Tool
from fastmcp.tools.base import ToolResult
from mcp_types import ToolAnnotations
from ninja.errors import HttpError
from pydantic import PrivateAttr, ValidationError

from apps.assistant.tools.redaction import redact_result
from apps.assistant.tools.registry import Permitted
from apps.assistant.tools.runner import TOOL_TIMEOUT_SECONDS, error_message, for_model
from apps.assistant.tools.spec import StepBlocked, ToolContext, ToolSpec
from apps.common.cache import cache
from apps.common.exceptions import KoraError
from apps.mcp_server.auth import principal_of
from apps.mcp_server.catalogue import DRAFTS, is_draft, offered_tools, scope_for

logger = logging.getLogger(__name__)

# Writing a prompt change asks a model, so drafts get longer than look-ups.
DRAFT_TIMEOUT_SECONDS = 90
# The same draft asked for again this soon is a retry, not a second draft.
RETRY_WINDOW_SECONDS = 600
# Setting something to the same value twice is harmless, and may be meant.
SAFE_TO_REPEAT = frozenset({"update_voice_agent_draft", "update_workflow_draft"})
# "'$step:1.voice_agent_id'" only means something inside an Ask Kora plan.
_PLAN_REFERENCE = re.compile(
    r",? or '\$step:[^']*'(?: for one an earlier step creates)?"
)


class KoraTool(Tool):
    """One Ask Kora tool, run for the person behind the request."""

    _spec: ToolSpec = PrivateAttr()

    @classmethod
    def of(cls, spec: ToolSpec) -> KoraTool:
        draft = is_draft(spec)
        tool = cls(
            name=spec.name,
            description=DRAFTS[spec.name] if draft else spec.description,
            parameters=_parameters(spec),
            annotations=ToolAnnotations(
                read_only_hint=not draft,
                destructive_hint=False,
                idempotent_hint=not draft or spec.name in SAFE_TO_REPEAT,
                open_world_hint=False,
            ),
            auth=_allowed(spec),
        )

        tool._spec = spec

        return tool

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        """Run a tool for a connected app, with the access of the person who signed in.

        Access is checked on every call, so losing a role takes effect at once. Tools
        that change things only make a draft for the person to approve in Kora. Results
        are redacted, and unexpected errors are logged and answered with a safe
        message.
        """

        spec = self._spec
        token = get_access_token()
        principal = principal_of(token) if token else None
        scope = await scope_for(spec, principal) if principal else None
        if token is None or principal is None or scope is None:
            raise ToolError("This person isn't allowed to use that.")

        try:
            args = spec.args_model.model_validate(arguments)
        except ValidationError as error:
            raise ToolError(_what_to_fix(error)) from None

        context = ToolContext(principal, scope, token.claims["timezone"])

        try:
            if is_draft(spec):
                data = await asyncio.wait_for(
                    make_draft(spec, context, args, app_id=token.claims["app_id"]),
                    timeout=DRAFT_TIMEOUT_SECONDS,
                )
            else:
                data = await asyncio.wait_for(
                    spec.function(context, args), timeout=TOOL_TIMEOUT_SECONDS
                )
        except StepBlocked as blocked:
            raise ToolError(str(blocked)) from None
        except Exception as error:
            if not isinstance(error, Http404 | HttpError | KoraError | TimeoutError):
                logger.exception("connected app tool failed tool=%s", spec.name)
            raise ToolError(error_message(error)) from None

        safe = redact_result(_with_full_links(data)).value
        return ToolResult(content=for_model(safe, Permitted(spec, scope)))


class KoraToolProvider(Provider):
    """Every tool an app could be given. FastMCP hides the ones the person may
    not use, and refuses them if called, by each tool's ``auth``."""

    def __init__(self) -> None:
        super().__init__()
        self._tools = {spec.name: KoraTool.of(spec) for spec in offered_tools()}

    async def _list_tools(self) -> Sequence[Tool]:
        return list(self._tools.values())

    async def _get_tool(self, name: str, version: Any = None) -> Tool | None:
        return self._tools.get(name)


async def make_draft(spec: ToolSpec, context: ToolContext, args: Any, *, app_id: str):
    """Check the draft, then make it, once however often the app retries."""

    assert spec.write is not None

    if spec.name in SAFE_TO_REPEAT:
        await spec.write.dry_run(context, args)
        return await spec.write.execute(context, args, f"mcp:{uuid4()}")

    request = json.dumps(
        [app_id, spec.name, args.model_dump(mode="json")], sort_keys=True
    )
    digest = hashlib.sha256(request.encode()).hexdigest()
    window = int(time.time() // RETRY_WINDOW_SECONDS)
    for recent in (window, window - 1):
        made = await spec.write.observe(context, args, f"mcp:{digest}:{recent}")
        if made is not None:
            return {**made, "note": "Already made a moment ago, so not made again."}

    if not await cache.aadd(f"mcp-draft:{digest}", 1, timeout=DRAFT_TIMEOUT_SECONDS):
        raise StepBlocked("This draft is already being made. Check again shortly.")

    try:
        await spec.write.dry_run(context, args)
        return await spec.write.execute(context, args, f"mcp:{digest}:{window}")
    finally:
        await cache.adelete(f"mcp-draft:{digest}")


def _allowed(spec: ToolSpec):
    async def check(context: AuthContext) -> bool:
        if context.token is None:
            return False
        return await scope_for(spec, principal_of(context.token)) is not None

    return check


def _parameters(spec: ToolSpec) -> dict[str, Any]:
    """The tool's input rules, without mentions of Ask Kora's plans."""

    def plain(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: plain(item) for key, item in value.items()}
        if isinstance(value, list):
            return [plain(item) for item in value]

        return _PLAN_REFERENCE.sub("", value) if isinstance(value, str) else value

    schema = plain(spec.args_model.model_json_schema())
    schema.pop("title", None)
    schema.pop("description", None)

    return schema


def _what_to_fix(error: ValidationError) -> str:
    problems = [
        f"{'.'.join(str(part) for part in item['loc']) or 'input'}: {item['msg']}"
        for item in error.errors(include_url=False, include_input=False)
    ]
    return "Fix these and try again. " + "; ".join(problems)


def _with_full_links(value: Any) -> Any:
    """Links into the console with its address, so they open from anywhere."""

    if isinstance(value, dict):
        return {
            key: f"{settings.FRONTEND_URL.rstrip('/')}{item}"
            if key == "link" and isinstance(item, str) and item.startswith("/")
            else _with_full_links(item)
            for key, item in value.items()
        }

    if isinstance(value, list | tuple):
        return [_with_full_links(item) for item in value]

    return value
