"""Structural checks shared with the canvas validator."""

from dataclasses import dataclass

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
    def kind(self):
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
    issues: list[dict] = []
    if not isinstance(document, dict):
        return [_error("Workflow document must be an object.")]
    if _schema_version(document.get("schema_version")) != 1:
        issues.append(_error("schema_version must be 1."))
    raw_nodes = document.get("nodes")
    edges = document.get("edges")
    if not isinstance(raw_nodes, list) or not isinstance(edges, list):
        issues.append(_error("Workflow needs nodes and edges."))
        return issues
    parsed = [_parse_node(raw) if isinstance(raw, dict) else None for raw in raw_nodes]
    ids, triggers, ends = _check_nodes(issues, parsed)
    nodes = [node for node in parsed if node is not None]
    if len(triggers) != 1:
        issues.append(_error("Workflow needs a single trigger node."))
    if not ends:
        issues.append(_error("Workflow needs at least one end node."))
    adjacency = _check_edges(issues, edges, ids)
    _check_branch_labels(issues, nodes, edges)
    if _has_cycle(adjacency):
        issues.append(_error("Cycle detected."))
    if len(triggers) == 1:
        _check_paths(issues, nodes, edges, adjacency, triggers[0], ends)
    if not any(item["severity"] == "error" for item in issues):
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
            issues.append(_error("A node is not an object."))
            continue
        if not node.id or node.id in ids:
            issues.append(_error("Each node needs a unique id."))
            continue
        ids.append(node.id)
        if node.raw.get("type") != "cx" or node.kind not in KINDS:
            issues.append(_error(f'Node "{node.id}" has an unknown kind.'))
            continue
        if any(not isinstance(value, str) for value in node.config.values()):
            issues.append(_error(f'Node "{node.id}" config values must be strings.'))
        check_config = _CONFIG_CHECKS.get(node.kind)
        if check_config:
            check_config(issues, node)
        if node.kind == "trigger":
            triggers.append(node.id)
        if node.kind == "end":
            ends.append(node.id)
    return ids, triggers, ends


def _check_trigger(issues: list[dict], node: _Node) -> None:
    if not str(node.config.get("event") or "").strip():
        issues.append(_error("Trigger needs a starting event."))
    expression = str(node.config.get("filter") or "").strip()
    if expression:
        _check_expression(issues, expression, "Trigger filter")


def _check_condition(issues: list[dict], node: _Node) -> None:
    _check_expression(
        issues, str(node.config.get("expression") or ""), f'"{node.label}"'
    )


def _check_agent(issues: list[dict], node: _Node) -> None:
    if not str(node.config.get("agent_version_id") or "").strip():
        issues.append(_error(f'Agent node "{node.label}" needs an agent version.'))
    channel = str(node.config.get("channel") or "voice").strip() or "voice"
    if channel not in {"voice", "digital"}:
        issues.append(
            _error(f'Agent node "{node.label}" channel must be voice or digital.')
        )


_CONFIG_CHECKS = {
    "trigger": _check_trigger,
    "condition": _check_condition,
    "agent": _check_agent,
}


def _check_edges(
    issues: list[dict], edges: list, ids: list[str]
) -> dict[str, list[str]]:
    """Check both ends of each connection and return each node's targets."""

    adjacency: dict[str, list[str]] = {node_id: [] for node_id in ids}
    for edge in edges:
        if not isinstance(edge, dict):
            issues.append(_error("A connection is not an object."))
            continue
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if source not in adjacency or target not in adjacency:
            issues.append(_error("Some connections reference missing nodes."))
            continue
        adjacency[source].append(target)
    return adjacency


def _check_branch_labels(issues: list[dict], nodes: list[_Node], edges: list) -> None:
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
                        "the line so the run knows when to take it."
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
    if orphans:
        issues.append(_warning(f"{len(orphans)} node(s) unreachable from the trigger."))
    if ends and not any(node_id in reachable for node_id in ends):
        issues.append(_error("No end node is reachable from the trigger."))
    edge_labels = _edge_labels(edges)
    for node in nodes:
        if node.id not in reachable:
            continue
        has_outgoing = bool(adjacency.get(node.id))
        if node.kind and node.kind != "end" and not has_outgoing:
            issues.append(_warning(f'"{node.label}" has no outgoing connection.'))
        if node.kind == "agent":
            _check_agent_exits(
                issues, node, edge_labels.get(node.id, set()), has_outgoing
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
    if "fallback" not in outs:
        needed = "a fallback edge"
        if has_outgoing:
            needed = "an outgoing edge labeled fallback"
        issues.append(_error(f'Agent node "{node.label}" needs {needed}.'))
    exit_on = str(node.config.get("exit_on") or _AGENT_EXIT_DEFAULT)
    for reason in {part.strip() for part in exit_on.split(",") if part.strip()}:
        if reason != "fallback" and reason not in outs:
            issues.append(
                _warning(
                    f'Agent node "{node.label}" declares exit "{reason}" '
                    "without a matching edge."
                )
            )


def blocking(issues: list[dict]) -> list[dict]:
    return [item for item in issues if item["severity"] == "error"]


def _check_expression(issues: list[dict], source: str, label: str) -> None:
    try:
        compile_expression(source)
    except ExprError as exc:
        issues.append(_error(f"{label}: {exc}"))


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


def _error(message: str) -> dict:
    return {"severity": "error", "message": message}


def _warning(message: str) -> dict:
    return {"severity": "warning", "message": message}


def _info(message: str) -> dict:
    return {"severity": "info", "message": message}
