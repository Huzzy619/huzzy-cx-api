"""What a tool is: its declaration, and the context it runs with (ASK-TOOL-01, 05).

A tool declares the permission its page route needs. When it can also run on
the user's own rows (interactions they handled, their own team), it declares
``own_permission`` too. Who sees what then follows from the role map in
``apps/common/permissions.py``; no tool checks roles itself.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from apps.common.permissions import Permission
from apps.common.security import SecurityContext

# Holding this permission means the user sees the whole organisation's
# interactions and figures. The role map gives it to owners, admins,
# supervisors and QA; agents hold the same interaction permissions but see
# only their own rows (01-scope.md §2).
ORGANISATION_WIDE = Permission.ANALYTICS_READ


class ToolKind(StrEnum):
    READ = "read"
    WRITE = "write"  # AK07: records a proposed plan step, never executes


class Scope(StrEnum):
    ORGANISATION = "organisation"
    OWN = "own"  # rows the user handled, their own team, themselves


class Redaction(StrEnum):
    """What a result may contain, and so what redaction it needs."""

    AGGREGATE = "aggregate"  # figures only: secret keys stripped
    RECORDS = "records"  # rows about people: phones and emails masked too
    TRANSCRIPT = "transcript"  # customer words: masked, and fenced as data


@dataclass(frozen=True)
class ToolContext:
    """Who the tool runs for. Built from the run, never from model arguments."""

    principal: SecurityContext
    scope: Scope
    timezone: str = "UTC"

    @property
    def organisation_id(self) -> str:
        return self.principal.organisation_id

    @property
    def membership_id(self) -> str | None:
        return self.principal.membership_id

    @property
    def user_id(self) -> str | None:
        return self.principal.user_id

    @property
    def own(self) -> bool:
        return self.scope == Scope.OWN


ToolFunction = Callable[[ToolContext, Any], Awaitable[Any]]


class Risk(StrEnum):
    """S11 tiers, as the plan card shows them (ASK-PLAN-UX-15)."""

    LOW = "low"
    MEDIUM = "medium"  # affects customers (AK08)
    HIGH = "high"  # needs someone else's approval (AK08)


@dataclass(frozen=True)
class Preview:
    """What a step will do, computed by code before anyone approves it
    (ASK-PLAN-02): the step in plain words and what changes."""

    description: str
    before: str = ""
    after: str = ""


class StepBlocked(Exception):
    """A dry run found the step can't run as it stands (e.g. nobody by that
    name). The message is shown on the step, which can't be approved until
    it is edited."""


@dataclass(frozen=True)
class WriteContract:
    """How a write tool previews, runs and checks a change (ASK-PLAN-01, 21, 22).

    The model never calls these: its call to a write tool only adds a step to
    a plan. They run in the plan engine, as the user, after approval.
    """

    # The step in plain words, with what changes. Raises StepBlocked.
    dry_run: Callable[[ToolContext, Any], Awaitable[Preview]]
    # Makes the change. Must be harmless to run twice with the same key.
    execute: Callable[[ToolContext, Any, str], Awaitable[dict[str, Any]]]
    # What happened for this key, or None if nothing did. Checked before a
    # step whose outcome isn't known runs again.
    observe: Callable[[ToolContext, Any, str], Awaitable[dict[str, Any] | None]]
    # The arguments the user may change on the plan card.
    editable_fields: tuple[str, ...] = ()
    risk: Risk = Risk.LOW
    # The step that reverses a done change, as {"tool", "args"}, from the
    # arguments and the result (which records what was there before). None,
    # or returning None: the change can't be undone (ASK-PLAN-40).
    inverse: Callable[[Any, dict[str, Any]], dict[str, Any] | None] | None = None
    # How long after the change Undo is offered.
    undo_window: timedelta = timedelta(hours=24)
    # Roles that must approve every run of this tool, whether or not the
    # organisation has set it up (e.g. a top-up goes to finance). Empty: only
    # when the organisation sends the tool for approval (ASK-PLAN-23).
    approval_roles: tuple[str, ...] = ()


class NoArgs(BaseModel):
    """For tools that take nothing."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    domain: str
    description: str
    # Plain words for the status line while the tool runs (ASK-UX-20).
    label: str
    permission: str | None
    function: ToolFunction
    args_model: type[BaseModel] = NoArgs
    # Enough for OWN results when the user lacks ``permission`` or isn't
    # organisation-wide. None: the tool has no OWN variant.
    own_permission: str | None = None
    # Further permissions the tool needs, at either scope.
    also_requires: tuple[str, ...] = ()
    kind: ToolKind = ToolKind.READ
    redaction: Redaction = Redaction.AGGREGATE
    # Questions the tool answers: retrieval matches on them, and they are
    # the tool-selection eval set (ASK-TOOL-12).
    examples: tuple[str, ...] = ()
    # Always offered when permitted, whatever the question (ASK-TOOL-11).
    core: bool = False
    # The page route this tool mirrors, as "module.function", for the
    # coverage report (ASK-TOOL-21).
    mirrors: str | None = None
    # Write tools only (kind WRITE): how the plan engine previews and runs it.
    write: WriteContract | None = None

    def scope_for(self, principal: SecurityContext) -> Scope | None:
        """The scope this user gets, or None when the tool is hidden."""

        if not all(principal.has_permission(p) for p in self.also_requires):
            return None

        has_own = self.own_permission is not None
        if self.permission is None or (
            principal.has_permission(self.permission)
            and (not has_own or principal.has_permission(ORGANISATION_WIDE))
        ):
            return Scope.ORGANISATION

        if has_own and principal.has_permission(self.own_permission or ""):
            return Scope.OWN

        return None

    def model_schema(self) -> dict[str, Any]:
        """The tool in the function format chat models take."""

        parameters = self.args_model.model_json_schema()
        parameters.pop("title", None)
        parameters.pop("description", None)

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
            },
        }
