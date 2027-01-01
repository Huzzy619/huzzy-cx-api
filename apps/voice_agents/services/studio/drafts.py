"""Agent Studio: draft autosave, versions, diffs, rollback and lint (S30).

The draft is the newest ``DRAFT`` version of an agent. Autosave edits it in
place instead of creating a version per save, so version numbers only move
when a new draft starts after a publish (or on rollback).
"""

import difflib
import hashlib
import json
import logging
import re
import uuid
from collections import Counter, defaultdict
from typing import Any

from apps.common.cache_layer import notify_changed
from apps.common.db import atomic_core
from apps.common.exceptions import KoraError, NotFoundError, ValidationError
from apps.voice_agents.models import VoiceAgent, VoiceAgentScenario, VoiceAgentVersion

logger = logging.getLogger(__name__)

# Prompt-ish fields whose diff is shown line by line (STUDIO-41).
LINE_DIFF_FIELDS = {
    "system_prompt",
    "greeting",
    "recording_disclosure",
    "welcome_config.message",
    "escalation_config.handoff_message",
}

FIELD_LABELS = {
    "greeting": "Greeting",
    "system_prompt": "Instructions",
    "language": "Language",
    "model": "Model",
    "temperature": "Temperature",
    "voice": "Voice",
    "mode": "Mode",
    "tools": "Kora abilities",
    "integration_tools": "Connected abilities",
    "knowledge_source_ids": "Knowledge sources",
    "sub_agents": "Specialists",
    "default_queue_id": "Default queue",
    "max_call_seconds": "Maximum call length",
    "recording_required": "Recording required",
    "simulation_recording": "Record test calls",
    "recording_disclosure": "Recording disclosure",
    "read_recording_disclosure": "Read disclosure aloud",
    "remember_conversations": "Remember past conversations",
}

# ~150 spoken words per minute.
SPOKEN_WORDS_PER_SECOND = 2.5
GREETING_MAX_SECONDS = 15


class DraftConflictError(KoraError):
    code = "draft_conflict"
    http_status = 409


def config_hash(config: dict | None) -> str:
    encoded = json.dumps(config or {}, sort_keys=True, default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


# What a scenario tests. Its name and id are labels, so renaming one keeps
# earlier runs valid; changing any of these makes them stale.
SCENARIO_CONTENT = (
    "persona",
    "goal",
    "opening",
    "script",
    "assertions",
    "critical",
    "judge_enabled",
)


def _scenario_content(row) -> dict:
    content = {name: getattr(row, name) for name in SCENARIO_CONTENT}

    # Left out when empty, so runs from before this field existed still count.
    if row.expectation:
        content["expectation"] = row.expectation

    return content


def suite_hash(config: dict | None, scenarios) -> str:
    """Identifies a suite run's inputs: the agent config and its scenarios.

    ``scenarios`` are ``VoiceAgentScenario`` rows (or anything with the same
    attributes). Order does not matter.
    """

    content = sorted(
        json.dumps(_scenario_content(row), sort_keys=True, default=str)
        for row in scenarios
    )
    encoded = "\n".join([config_hash(config), *content]).encode()
    return hashlib.sha256(encoded).hexdigest()


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    """Dotted paths for nested objects; lists stay whole values."""

    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, inner in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(inner, dict):
                out |= _flatten(inner, path)
            else:
                out[path] = inner

        return out

    return {prefix: value} if prefix else {}


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def field_label(path: str) -> str:
    if path in FIELD_LABELS:
        return FIELD_LABELS[path]
    return " › ".join(part.replace("_", " ").capitalize() for part in path.split("."))


def with_defaults(config: dict | None) -> dict:
    """The config as the runtime sees it: every default filled in.

    The editor sends whole sub-objects (speech, call, escalation …) while an
    API-made config may omit them; both mean the same, so diffs compare this.
    """

    from pydantic import BaseModel
    from pydantic import ValidationError as PydanticValidationError

    from apps.voice_agents.schemas import VoiceAgentConfig

    raw = dict(config or {})

    try:
        parsed = VoiceAgentConfig.model_validate(raw)
    except PydanticValidationError:
        return raw

    def fill(model: BaseModel) -> dict:
        """Fill in every nested section with its defaults, so the studio has all fields.

        A section that cannot be made without values stays empty.
        """

        out = {}
        for name, info in type(model).model_fields.items():
            value = getattr(model, name)
            annotation = info.annotation
            nested = next(
                (
                    arg
                    for arg in getattr(annotation, "__args__", (annotation,))
                    if isinstance(arg, type) and issubclass(arg, BaseModel)
                ),
                None,
            )

            if value is None and nested is not None:
                try:
                    value = nested()
                except PydanticValidationError:
                    value = None

            out[name] = fill(value) if isinstance(value, BaseModel) else value

        return out

    return json.loads(json.dumps(fill(parsed), default=str))


def diff_configs(before: dict | None, after: dict | None) -> list[dict]:
    """Field-by-field changes from ``before`` to ``after``.

    Defaults are filled on both sides and missing and empty values are treated
    alike, so normalisation noise never counts as a change.
    """

    a, b = _flatten(with_defaults(before)), _flatten(with_defaults(after))
    changes: list[dict] = []
    for path in sorted(set(a) | set(b)):
        old, new = a.get(path), b.get(path)
        if _empty(old) and _empty(new):
            continue
        if old == new:
            continue

        kind = "added" if _empty(old) else "removed" if _empty(new) else "changed"
        row: dict[str, Any] = {
            "field": path,
            "label": field_label(path),
            "kind": kind,
            "before": old,
            "after": new,
        }

        if path in LINE_DIFF_FIELDS or (
            isinstance(old, str) and isinstance(new, str) and "\n" in old + new
        ):
            row["lines"] = line_diff(str(old or ""), str(new or ""))

        changes.append(row)

    return changes


def line_diff(before: str, after: str) -> list[dict]:
    out: list[dict] = []
    for line in difflib.ndiff(before.splitlines(), after.splitlines()):
        op = line[:2]
        if op == "? ":
            continue

        out.append(
            {
                "op": {"+ ": "add", "- ": "remove"}.get(op, "same"),
                "text": line[2:],
            }
        )

    return out


# ---------------------------------------------------------------------------
# Draft
# ---------------------------------------------------------------------------


def _current_draft(agent: VoiceAgent) -> VoiceAgentVersion | None:
    return (
        agent.versions.filter(status=VoiceAgentVersion.Status.DRAFT)
        .order_by("-version")
        .first()
    )


def _live(agent: VoiceAgent) -> VoiceAgentVersion | None:
    if not agent.active_version_id:
        return None
    return VoiceAgentVersion.objects.filter(pk=agent.active_version_id).first()


def _next_number(agent: VoiceAgent) -> int:
    return (
        agent.versions.order_by("-version").values_list("version", flat=True).first()
        or 0
    ) + 1


def _normalise(config: dict) -> dict:
    from apps.voice_agents.config_normalize import normalize_voice_agent_config

    try:
        return normalize_voice_agent_config(config)
    except ValueError as exc:
        raise ValidationError(f"Invalid voice agent config: {exc}") from exc


def _state(agent: VoiceAgent) -> dict:
    draft = _current_draft(agent)
    live = _live(agent)
    changes = (
        diff_configs(live.config if live else {}, draft.config)
        if draft is not None
        else []
    )

    return {
        "draft": draft,
        "live": live,
        "changes_ahead": len(changes),
        "draft_hash": config_hash(draft.config) if draft is not None else None,
        "live_hash": config_hash(live.config) if live is not None else None,
    }


@atomic_core
def studio_state(*, voice_agent: VoiceAgent) -> dict:
    agent = VoiceAgent.objects.get(pk=voice_agent.pk)
    return _state(agent)


@atomic_core
def save_draft(
    *, voice_agent: VoiceAgent, config: dict, base_hash: str | None = None
) -> dict:
    """Autosave (INT-43). Idempotent: the same config twice is one write.

    ``base_hash`` is the draft hash the editor last saw. When the stored draft
    has moved on since (another tab, another designer) the save is refused
    with a conflict rather than silently overwriting it.
    """

    agent = VoiceAgent.objects.select_for_update().get(pk=voice_agent.pk)
    normalized = _normalise(config)
    new_hash = config_hash(normalized)
    draft = _current_draft(agent)

    if draft is not None:
        stored_hash = config_hash(draft.config)
        if stored_hash == new_hash:
            return _state(agent) | {"saved": False}

        if base_hash and base_hash != stored_hash:
            logger.info(
                "studio.autosave_conflict",
                extra={"voice_agent_id": str(agent.id), "draft_id": str(draft.id)},
            )
            raise DraftConflictError(
                "This draft was changed somewhere else. Reload to see the latest.",
                draft_hash=stored_hash,
            )

        draft.config = normalized
        draft.save(update_fields=["config", "updated_at"])

        return _state(agent) | {"saved": True}

    live = _live(agent)
    if live is not None and config_hash(live.config) == new_hash:
        # Nothing differs from live: no draft to start.
        return _state(agent) | {"saved": False}

    VoiceAgentVersion.objects.create(
        voice_agent=agent,
        version=_next_number(agent),
        config=normalized,
        status=VoiceAgentVersion.Status.DRAFT,
    )

    return _state(agent) | {"saved": True}


# ---------------------------------------------------------------------------
# Versions, diff, rollback
# ---------------------------------------------------------------------------


def resolve_version_ref(agent: VoiceAgent, ref: str) -> VoiceAgentVersion:
    """``draft``, ``live``, a version number or a version id."""

    ref = str(ref).strip()
    version: VoiceAgentVersion | None

    if ref == "draft":
        version = _current_draft(agent)
    elif ref == "live":
        version = _live(agent)
    elif ref.isdigit():
        version = agent.versions.filter(version=int(ref)).first()
    else:
        try:
            version = agent.versions.filter(pk=uuid.UUID(ref)).first()
        except ValueError:
            version = None

    if version is None:
        raise NotFoundError(f"Version {ref} not found.")

    return version


@atomic_core
def list_versions(*, voice_agent: VoiceAgent) -> list[dict]:
    """The agent's versions, each with its latest test result.

    Results are matched by a hash of the settings and scenarios, so changing either
    means "not tested". Only the current draft is listed.
    """

    from apps.voice_agents.models import SuiteRun

    agent = VoiceAgent.objects.get(pk=voice_agent.pk)
    rows = list(
        agent.versions.exclude(status=VoiceAgentVersion.Status.ARCHIVED)
        .select_related("published_by", "source_version")
        .order_by("-version")
    )

    scenarios = list(VoiceAgentScenario.objects.filter(voice_agent=agent))
    runs: dict[str, SuiteRun] = {}
    for run in SuiteRun.objects.filter(
        voice_agent=agent, status=SuiteRun.Status.COMPLETED
    ).order_by("created_at"):
        runs[run.suite_hash] = run  # newest wins

    out = []
    for row in rows:
        if row.status == VoiceAgentVersion.Status.DRAFT and row.id != getattr(
            _current_draft(agent), "id", None
        ):
            # Superseded drafts from before autosave: not useful history.
            continue

        run = runs.get(suite_hash(row.config, scenarios))
        user = row.published_by
        out.append(
            {
                "id": row.id,
                "version": row.version,
                "status": row.status,
                "is_live": row.id == agent.active_version_id,
                "published_at": row.published_at,
                "published_by": (
                    (user.full_name or user.email) if user is not None else None
                ),
                "source_version": (
                    row.source_version.version if row.source_version else None
                ),
                "suite": (
                    {
                        "run_id": run.id,
                        "passed": run.passed,
                        "total": run.total,
                        "critical_failed": run.critical_failed,
                    }
                    if run is not None
                    else None
                ),
            }
        )

    return out


@atomic_core
def diff_versions(*, voice_agent: VoiceAgent, a: str, b: str) -> dict:
    agent = VoiceAgent.objects.get(pk=voice_agent.pk)
    left = resolve_version_ref(agent, a)
    right = resolve_version_ref(agent, b)

    return {
        "from": {"id": left.id, "version": left.version, "status": left.status},
        "to": {"id": right.id, "version": right.version, "status": right.status},
        "changes": diff_configs(left.config, right.config),
    }


@atomic_core
def create_rollback_version(
    *, voice_agent: VoiceAgent, version_ref: str
) -> VoiceAgentVersion:
    """A new version carrying an old version's config (STUDIO-42)."""

    agent = VoiceAgent.objects.select_for_update().get(pk=voice_agent.pk)
    source = resolve_version_ref(agent, version_ref)
    if source.status == VoiceAgentVersion.Status.DRAFT:
        raise ValidationError("Roll back to a published version, not a draft.")
    if source.id == agent.active_version_id:
        raise ValidationError(f"v{source.version} is already live.")

    return VoiceAgentVersion.objects.create(
        voice_agent=agent,
        version=_next_number(agent),
        config=dict(source.config or {}),
        status=VoiceAgentVersion.Status.DRAFT,
        source_version=source,
    )


@atomic_core
def discard_version(*, version: VoiceAgentVersion) -> None:
    """Archive an unpublished rollback version whose publish was refused."""

    VoiceAgentVersion.objects.filter(
        pk=version.pk, status=VoiceAgentVersion.Status.DRAFT
    ).update(status=VoiceAgentVersion.Status.ARCHIVED)
    # ``update`` sends no signal; tell the cache the latest version changed.
    notify_changed(VoiceAgentVersion, [version])


# ---------------------------------------------------------------------------
# Lint (STUDIO-13)
# ---------------------------------------------------------------------------


def _section(config: dict, key: str) -> dict:
    value = config.get(key)
    return value if isinstance(value, dict) else {}


def lint_config(
    *,
    config: dict,
    integration_tools: dict[str, dict] | None = None,
    covered_tools: set[str] | None = None,
) -> list[dict]:
    """Advisory checks. ``integration_tools`` maps enabled tool name → info.

    Each item: ``key``, ``section`` (core | tools), ``severity`` (warning),
    ``message``.
    """

    from apps.voice_agents.schemas import APPROVED_TOOL_NAMES

    integration_tools = integration_tools or {}
    items: list[dict] = []

    def add(key: str, section: str, message: str) -> None:
        items.append(
            {"key": key, "section": section, "severity": "warning", "message": message}
        )

    tools = [t for t in config.get("tools") or [] if isinstance(t, str)]
    bound = [t for t in config.get("integration_tools") or [] if isinstance(t, str)]
    escalation = _section(config, "escalation_config")
    if "request_human_handoff" not in tools and not escalation.get("enable_escalation"):
        add(
            "no_escalation",
            "core",
            "No escalation path: callers cannot reach a person. Turn on escalation "
            "or enable the human handoff tool.",
        )

    prompt = str(config.get("system_prompt") or "")
    enabled = set(tools) | set(bound)
    known = set(APPROVED_TOOL_NAMES) | set(integration_tools)
    for name in sorted(known - enabled):
        if re.search(rf"\b{re.escape(name)}\b", prompt):
            add(
                f"prompt_disabled_tool:{name}",
                "tools",
                f"The prompt mentions {name}, but that tool is not enabled.",
            )

    mode = str(config.get("mode") or "voice")
    greeting = str(config.get("greeting") or "")
    seconds = len(greeting.split()) / SPOKEN_WORDS_PER_SECOND
    if mode in {"voice", "both"} and seconds > GREETING_MAX_SECONDS:
        add(
            "greeting_too_long",
            "core",
            f"The greeting takes about {round(seconds)} s to say. Keep it under "
            f"{GREETING_MAX_SECONDS} s.",
        )

    for name in bound:
        info = integration_tools.get(name)
        if not info:
            continue

        if info.get("action_tier") in {"write", "high_risk"} and not info.get(
            "hra_code"
        ):
            add(
                f"ungated_mutating_tool:{name}",
                "tools",
                f"{name} changes data but has no approval policy.",
            )

    if covered_tools is not None:
        for name in [*tools, *bound]:
            if name in {"end_interaction"}:
                continue
            if name not in covered_tools:
                add(
                    f"tool_uncovered:{name}",
                    "tools",
                    f"No test scenario checks {name}.",
                )

    return items


async def lint_for_agent(*, voice_agent: VoiceAgent, config: dict) -> list[dict]:
    from apps.integrations.models import ToolDefinition

    integration = {
        row["name"]: row
        async for row in ToolDefinition.objects.filter(
            organisation_id=voice_agent.organisation_id,
            status=ToolDefinition.Status.ENABLED,
        ).values("name", "action_tier", "hra_code")
    }

    covered: set[str] = set()
    async for assertions in VoiceAgentScenario.objects.filter(
        voice_agent=voice_agent
    ).values_list("assertions", flat=True):
        if isinstance(assertions, dict):
            for key in ("must_call", "must_not_call"):
                covered |= {str(t) for t in assertions.get(key) or []}

    return lint_config(
        config=config, integration_tools=integration, covered_tools=covered
    )


# ---------------------------------------------------------------------------
# Agent list (STUDIO-01) and bound channels (STUDIO-43)
# ---------------------------------------------------------------------------


def bound_numbers(agent: VoiceAgent) -> list[dict]:
    from apps.telephony.models import InboundDid

    return [
        {"e164": e164, "version": version}
        for e164, version in InboundDid.objects.filter(
            organisation_id=agent.organisation_id,
            voice_agent_version__voice_agent=agent,
        )
        .order_by("e164")
        .values_list("e164", "voice_agent_version__version")
    ]


@atomic_core
def agents_overview(*, organisation_id) -> list[dict]:
    """Every agent with its live version, draft, numbers and test state.

    ``_stale`` is added when the agent or its scenarios changed after the last run.
    """

    from apps.telephony.models import InboundDid
    from apps.voice_agents.models import SuiteRun

    # One query per kind of record, not per agent.
    agents = list(
        VoiceAgent.objects.filter(organisation_id=organisation_id)
        .select_related("active_version")
        .order_by("name")
    )

    drafts = {
        version.voice_agent_id: version
        for version in VoiceAgentVersion.objects.filter(
            voice_agent__in=agents, status=VoiceAgentVersion.Status.DRAFT
        ).order_by("version")
    }

    runs = {
        run.voice_agent_id: run
        for run in SuiteRun.objects.filter(voice_agent__in=agents)
        .exclude(status__in=[SuiteRun.Status.QUEUED, SuiteRun.Status.RUNNING])
        .order_by("voice_agent_id", "-created_at")
        .distinct("voice_agent_id")
    }

    scenarios = defaultdict(list)
    for scenario in VoiceAgentScenario.objects.filter(voice_agent__in=agents):
        scenarios[scenario.voice_agent_id].append(scenario)

    channels = Counter(
        InboundDid.objects.filter(
            organisation_id=organisation_id,
            voice_agent_version__voice_agent__in=agents,
        ).values_list("voice_agent_version__voice_agent_id", flat=True)
    )

    out = []
    for agent in agents:
        draft, live = drafts.get(agent.id), agent.active_version
        current = draft or live
        run = runs.get(agent.id)
        suite = "never_run"

        if run is not None:
            suite = "pass" if run.failed == 0 else "fail"
            if current is not None and run.suite_hash != suite_hash(
                current.config, scenarios[agent.id]
            ):
                suite += "_stale"

        out.append(
            {
                "id": str(agent.id),
                "name": agent.name,
                "status": agent.status,
                "live_version": live.version if live else None,
                "has_draft": draft is not None,
                "changes_ahead": len(diff_configs(live.config, draft.config))
                if live and draft
                else None,
                "channels": channels[agent.id],
                "suite_status": suite,
                "last_edited_at": current.updated_at if current else agent.updated_at,
            }
        )

    return out
