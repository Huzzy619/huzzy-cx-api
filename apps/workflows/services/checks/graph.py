"""Structural checks shared with the canvas validator."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from apps.workflows.services.expressions import ExprError, compile_expression

KINDS = frozenset(
    {
        "trigger",
        "agent",
        "question",
        "verify",
        "condition",
        "action",
        "human",
        "timer",
        "approval",
        "jev",
        "subgraph",
        "end",
    }
)

# The settings the runtime and the designer read, per kind. Any other setting is
# saved and silently ignored (a hand-over with "queue_id" never reaches a queue).
CONFIG_KEYS: dict[str, frozenset[str]] = {
    "trigger": frozenset({"event", "filter"}),
    "agent": frozenset(
        {
            "channel",
            "agent_version_id",
            "exit_on",
            "max_turns",
            "idle_seconds",
            "outcome_key",
        }
    ),
    "question": frozenset({"prompt"}),
    "verify": frozenset({"method"}),
    "condition": frozenset({"expression"}),
    "timer": frozenset({"seconds"}),
    "jev": frozenset({"prompt"}),
    "action": frozenset({"operation", "policy"}),
    "approval": frozenset({"action", "amount"}),
    "human": frozenset({"queue"}),
    "subgraph": frozenset({"name"}),
    "end": frozenset({"outcome"}),
}

# Steps that can be saved but do nothing when a run reaches them.
UNAVAILABLE_KINDS = frozenset({"question", "verify", "subgraph"})

START_EVENTS = frozenset(
    {"inbound.voice", "inbound.message", "campaign.dial", "interaction.completed"}
)
_CALL_STARTS = frozenset({"inbound.voice", "campaign.dial"})

# The paths a step takes when it did not work out.
_PROBLEM_PATHS = {
    "action": frozenset({"error", "fallback"}),
    "human": frozenset({"error"}),
    "approval": frozenset({"error"}),
}

_AGENT_EXIT_DEFAULT = "end_interaction,handoff,fallback"

# Every path leaving these steps must say which outcome it is for (DAG-22/51).
BRANCHING_KINDS = frozenset({"condition", "agent", "jev"})


@dataclass(frozen=True)
class _Node:
    """One canvas node, with missing or malformed parts read as empty."""

    raw: dict
    id: str
    data: dict
    config: dict

    @property
    def kind(self) -> Any:
        kind = self.data.get("kind")
        # A list or object is no kind, and would break the set lookups.
        return str(kind) if isinstance(kind, list | dict) else kind

    @property
    def label(self):
        return self.data.get("label") or self.id


def _parse_node(raw: dict) -> _Node:
    data = _as_dict(raw.get("data"))
    return _Node(
        raw=raw,
        id=str(raw.get("id") or ""),
        data=data,
        config=_as_dict(data.get("config")),
    )


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _schema_version(value) -> int:
    """The version as a number; 0 when it can't be read as one."""

    try:
        return int(value or 0)
    except TypeError, ValueError, OverflowError:
        return 0


def issues_for(document: dict) -> list[dict]:
    """Every problem in a workflow drawing, for the canvas and for publishing.

    Damage that makes the rest unreadable returns early. Paths are checked only
    when there is exactly one trigger, because otherwise there is no single start.
    """

    issues: list[dict] = []

    if not isinstance(document, dict):
        return [_error("Workflow document must be an object.", code="document_damaged")]
    if _schema_version(document.get("schema_version")) != 1:
        issues.append(_error("schema_version must be 1.", code="document_damaged"))

    raw_nodes = document.get("nodes")
    edges = document.get("edges")
    if not isinstance(raw_nodes, list) or not isinstance(edges, list):
        issues.append(
            _error("Workflow needs nodes and edges.", code="document_damaged")
        )
        return issues

    parsed = [_parse_node(raw) if isinstance(raw, dict) else None for raw in raw_nodes]
    ids, triggers, ends = _check_nodes(issues, parsed)
    nodes = [node for node in parsed if node is not None]

    if len(triggers) != 1:
        code = "trigger_extra" if triggers else "trigger_missing"
        issues.append(_error("Workflow needs a single trigger node.", code=code))

    if not ends:
        issues.append(
            _error("Workflow needs at least one end node.", code="end_missing")
        )

    adjacency = _check_edges(issues, edges, ids)
    _check_branch_labels(issues, nodes, edges)

    if _has_cycle(adjacency):
        issues.append(_error("Cycle detected.", code="loop"))
    if len(triggers) == 1:
        _check_paths(issues, nodes, edges, adjacency, triggers[0], ends)
    if not blocking(issues):
        issues.append(_info("No structural problems found in this draft."))

    return issues


def _check_nodes(
    issues: list[dict], nodes: list[_Node | None]
) -> tuple[list[str], list[str], list[str]]:
    """Check each node on its own. Returns all ids, trigger ids and end ids."""

    ids: list[str] = []
    triggers: list[str] = []
    ends: list[str] = []
    for node in nodes:
        if node is None:
            issues.append(_error("A node is not an object.", code="document_damaged"))
            continue

        if not node.id or node.id in ids:
            issues.append(
                _error("Each node needs a unique id.", code="document_damaged")
            )
            continue

        ids.append(node.id)

        if node.raw.get("type") != "cx" or node.kind not in KINDS:
            issues.append(
                _error(
                    f'Node "{node.id}" has an unknown kind.',
                    node_id=node.id,
                    code="step_damaged",
                )
            )
            continue

        if any(not isinstance(value, str) for value in node.config.values()):
            issues.append(
                _error(
                    f'Node "{node.id}" config values must be strings.',
                    node_id=node.id,
                    code="step_damaged",
                )
            )

        _check_step_runs(issues, node)
        check_config = _CONFIG_CHECKS.get(node.kind)
        if check_config:
            check_config(issues, node)
        if node.kind == "trigger":
            triggers.append(node.id)
        if node.kind == "end":
            ends.append(node.id)

    return ids, triggers, ends


def _check_trigger(issues: list[dict], node: _Node) -> None:
    event = _setting(node, "event")
    if not event:
        issues.append(
            _error(
                "Trigger needs a starting event.",
                node_id=node.id,
                code="start_event_missing",
            )
        )
    elif event not in START_EVENTS:
        issues.append(
            _error(
                f'Nothing starts "{node.label}". Choose what starts this workflow.',
                node_id=node.id,
                code="start_unknown",
            )
        )
    elif event == "inbound.message":
        issues.append(
            _error(
                "Workflows can't start from a customer message yet. Attach an agent "
                "to the messaging channel instead.",
                node_id=node.id,
                code="start_unavailable",
            )
        )

    expression = _setting(node, "filter")
    if expression:
        _check_expression(
            issues, expression, "Trigger filter", node.id, "filter_invalid"
        )


def _setting(node: _Node, name: str) -> str:
    return str(node.config.get(name) or "").strip()


def _check_step_runs(issues: list[dict], node: _Node) -> None:
    """A step must do something, and every setting saved on it must be read."""

    if node.kind in UNAVAILABLE_KINDS:
        issues.append(
            _error(
                f'"{node.label}" doesn\'t work yet. Remove it to publish.',
                node_id=node.id,
                code="step_unavailable",
            )
        )

    known = CONFIG_KEYS.get(node.kind, frozenset())
    unread = sorted(
        str(name)
        for name, value in node.config.items()
        if name not in known and value not in ("", None)
    )
    if unread:
        issues.append(
            _error(
                f'"{node.label}" has a saved setting that is never used '
                f"({', '.join(unread)}). Remove it, then check the step.",
                node_id=node.id,
                code="setting_unread",
            )
        )


def _check_human(issues: list[dict], node: _Node) -> None:
    if not _setting(node, "queue"):
        issues.append(
            _error(
                f'"{node.label}" has no queue, so nobody would get the customer. '
                "Choose a queue.",
                node_id=node.id,
                code="queue_missing",
            )
        )


def _check_timer(issues: list[dict], node: _Node) -> None:
    seconds = _setting(node, "seconds")
    if not (seconds.isascii() and seconds.isdigit()):
        issues.append(
            _error(
                f'"{node.label}" needs a whole number of seconds to wait.',
                node_id=node.id,
                code="wait_invalid",
            )
        )


def _check_action(issues: list[dict], node: _Node) -> None:
    if not _setting(node, "operation"):
        issues.append(
            _error(
                f'"{node.label}" has nothing to do. Choose what it should do.',
                node_id=node.id,
                code="action_missing",
            )
        )


def _check_approval(issues: list[dict], node: _Node) -> None:
    if not _setting(node, "action"):
        issues.append(
            _error(
                f'"{node.label}" doesn\'t say what needs approval.',
                node_id=node.id,
                code="approval_policy_missing",
            )
        )

    if amount_of(node.config.get("amount")) is None:
        issues.append(
            _error(
                f'"{node.label}" needs an amount, in numbers only.',
                node_id=node.id,
                code="approval_amount_invalid",
            )
        )


def amount_of(value) -> Decimal | None:
    """The amount as a number, or None when it isn't one a person can approve."""

    try:
        amount = Decimal(str(value or "").strip())
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _check_condition(issues: list[dict], node: _Node) -> None:
    _check_expression(
        issues,
        str(node.config.get("expression") or ""),
        f'"{node.label}"',
        node.id,
        "rule_invalid",
    )


def _check_agent(issues: list[dict], node: _Node) -> None:
    if not str(node.config.get("agent_version_id") or "").strip():
        issues.append(
            _error(
                f'Agent node "{node.label}" needs an agent version.',
                node_id=node.id,
                code="agent_missing",
            )
        )

    channel = str(node.config.get("channel") or "voice").strip() or "voice"
    if channel not in {"voice", "digital"}:
        issues.append(
            _error(
                f'Agent node "{node.label}" channel must be voice or digital.',
                node_id=node.id,
                code="channel_invalid",
            )
        )


_CONFIG_CHECKS = {
    "trigger": _check_trigger,
    "condition": _check_condition,
    "agent": _check_agent,
    "human": _check_human,
    "timer": _check_timer,
    "action": _check_action,
    "approval": _check_approval,
}


def _check_edges(
    issues: list[dict], edges: list, ids: list[str]
) -> dict[str, list[str]]:
    """Check both ends of each connection and return each node's targets."""

    adjacency: dict[str, list[str]] = {node_id: [] for node_id in ids}
    for edge in edges:
        if not isinstance(edge, dict):
            issues.append(_error("A connection is not an object.", code="line_loose"))
            continue

        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if source not in adjacency or target not in adjacency:
            issues.append(
                _error("Some connections reference missing nodes.", code="line_loose")
            )
            continue

        adjacency[source].append(target)

    return adjacency


def _check_branch_labels(issues: list[dict], nodes: list[_Node], edges: list) -> None:
    """Paths out of a branching step need a label. One report per step is enough."""

    labels = {
        node.id: str(node.data.get("label") or node.raw.get("id"))
        for node in nodes
        if node.kind in BRANCHING_KINDS
    }

    flagged: set[str] = set()
    for edge in edges:
        if not isinstance(edge, dict):
            continue

        source = str(edge.get("source") or "")
        if source in labels and source not in flagged:
            if not str(edge.get("label") or "").strip():
                flagged.add(source)
                issues.append(
                    _error(
                        f'"{labels[source]}" has a path with no label. Name it on '
                        "the line so the run knows when to take it.",
                        node_id=source,
                        edge_id=str(edge.get("id") or "") or None,
                        code="path_unnamed",
                    )
                )


def _check_paths(
    issues: list[dict],
    nodes: list[_Node],
    edges: list,
    adjacency: dict[str, list[str]],
    trigger_id: str,
    ends: list[str],
) -> None:
    """Check what can be reached from the one trigger, and where it leads."""

    reachable = _reach(trigger_id, adjacency)
    orphans = [
        node_id
        for node_id in adjacency
        if node_id != trigger_id and node_id not in reachable
    ]

    names = {node.id: node.label for node in nodes}
    for node_id in orphans:
        issues.append(
            _warning(
                f'"{names[node_id]}" can\'t be reached from the trigger.',
                node_id=node_id,
                code="step_unreachable",
            )
        )

    if ends and not any(node_id in reachable for node_id in ends):
        issues.append(
            _error("No end node is reachable from the trigger.", code="end_unreachable")
        )

    edge_labels = _edge_labels(edges)
    _check_first_step(issues, nodes, adjacency, trigger_id)

    for node in nodes:
        if node.id not in reachable:
            continue

        has_outgoing = bool(adjacency.get(node.id))
        if node.kind and node.kind != "end" and not has_outgoing:
            issues.append(
                _warning(
                    f'"{node.label}" has no outgoing connection.',
                    node_id=node.id,
                    code="step_dead_end",
                )
            )

        if node.kind == "agent":
            _check_agent_exits(
                issues, node, edge_labels.get(node.id, set()), has_outgoing
            )
        elif has_outgoing:
            _check_result_paths(issues, node, edges)


def _check_first_step(
    issues: list[dict],
    nodes: list[_Node],
    adjacency: dict[str, list[str]],
    trigger_id: str,
) -> None:
    by_id = {node.id: node for node in nodes}
    first = [by_id[target] for target in adjacency[trigger_id] if target in by_id]
    if _setting(by_id[trigger_id], "event") not in _CALL_STARTS or not first:
        return

    if first[0].kind != "agent":
        issues.append(
            _warning(
                f'Calls are answered straight away, so "{first[0].label}" won\'t hold '
                "the caller. Start with an AI agent.",
                node_id=first[0].id,
                code="call_not_answered_by_agent",
            )
        )


def _check_result_paths(issues: list[dict], node: _Node, edges: list) -> None:
    """Paths that a run would never take, or that hide a failure."""

    lines = [
        edge
        for edge in edges
        if isinstance(edge, dict) and str(edge.get("source") or "") == node.id
    ]

    labels = [str(edge.get("label") or "").strip() for edge in lines]
    if node.kind == "approval" and set(labels) == {"rejected"}:
        issues.append(
            _error(
                f'"{node.label}" only says what happens when it is declined. Add a '
                "path for when it is approved.",
                node_id=node.id,
                code="approved_path_missing",
            )
        )

    unnamed = [edge for edge, label in zip(lines, labels, strict=True) if not label]
    if len(unnamed) > 1 and node.kind not in BRANCHING_KINDS:
        issues.append(
            _warning(
                f'"{node.label}" has {len(unnamed)} paths with no name. Only the '
                "first is ever taken.",
                node_id=node.id,
                edge_id=str(unnamed[1].get("id") or "") or None,
                code="extra_path",
            )
        )

    problem_paths = _PROBLEM_PATHS.get(node.kind)
    if problem_paths and not problem_paths & set(labels):
        issues.append(
            _warning(
                f'"{node.label}" has no path for when it doesn\'t work. Add one, '
                "such as handing over to a person.",
                node_id=node.id,
                code="problem_path_missing",
            )
        )


def _edge_labels(edges: list) -> dict[str, set[str]]:
    labels: dict[str, set[str]] = {}
    for edge in edges:
        if not isinstance(edge, dict):
            continue

        label = str(edge.get("label") or "").strip()
        if label:
            labels.setdefault(str(edge.get("source") or ""), set()).add(label)

    return labels


def _check_agent_exits(
    issues: list[dict], node: _Node, outs: set[str], has_outgoing: bool
) -> None:
    """An agent step needs a ``fallback`` path and one for each exit it lists.

    Fallback is what the run takes when the agent fails or never finishes, so a
    missing one blocks publishing. The others are only warnings.
    """

    if "fallback" not in outs:
        needed = "a fallback edge"

        if has_outgoing:
            needed = "an outgoing edge labeled fallback"

        issues.append(
            _error(
                f'Agent node "{node.label}" needs {needed}.',
                node_id=node.id,
                code="fallback_missing",
            )
        )

    exit_on = str(node.config.get("exit_on") or _AGENT_EXIT_DEFAULT)
    for reason in {part.strip() for part in exit_on.split(",") if part.strip()}:
        if reason != "fallback" and reason not in outs:
            issues.append(
                _warning(
                    f'Agent node "{node.label}" declares exit "{reason}" '
                    "without a matching edge.",
                    node_id=node.id,
                    code="exit_unmatched",
                    about=reason,
                )
            )


def blocking(issues: list[dict]) -> list[dict]:
    return [item for item in issues if item["severity"] == "error"]


def _check_expression(
    issues: list[dict], source: str, label: str, node_id: str, code: str
) -> None:
    try:
        compile_expression(source)
    except ExprError as exc:
        issues.append(_error(f"{label}: {exc}", node_id=node_id, code=code))


def _has_cycle(adjacency: dict[str, list[str]]) -> bool:
    visiting: set[str] = set()
    visited: set[str] = set()

    def walk(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False

        visiting.add(node)

        for nxt in adjacency.get(node, []):
            if walk(nxt):
                return True

        visiting.remove(node)
        visited.add(node)

        return False

    return any(walk(node) for node in adjacency)


def _reach(start: str, adjacency: dict[str, list[str]]) -> set[str]:
    seen = {start}
    stack = [start]
    while stack:
        current = stack.pop()
        for nxt in adjacency.get(current, []):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)

    return seen


def issue(
    severity: str,
    message: str,
    *,
    node_id: str | None = None,
    edge_id: str | None = None,
    code: str | None = None,
    about: str | None = None,
) -> dict:
    """One finding. ``node_id`` and ``edge_id`` let the canvas mark the place;
    ``code`` picks its explanation (``explain.py``) and ``about`` fills it in."""

    where = {"node_id": node_id, "edge_id": edge_id, "code": code, "about": about}
    return {
        "severity": severity,
        "message": message,
        **{key: value for key, value in where.items() if value},
    }


def _error(message: str, *, code: str, **where) -> dict:
    return issue("error", message, code=code, **where)


def _warning(message: str, *, code: str, **where) -> dict:
    return issue("warning", message, code=code, **where)


def _info(message: str) -> dict:
    return issue("info", message, code="clean")
