"""Structural checks shared with the canvas validator."""

from __future__ import annotations

from apps.workflows.services.expressions import ExprError, compile_expression

KINDS = frozenset(
    {
        "trigger",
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


def issues_for(document: dict) -> list[dict]:
    issues: list[dict] = []
    if not isinstance(document, dict):
        return [_error("Workflow document must be an object.")]
    if int(document.get("schema_version") or 0) != 1:
        issues.append(_error("schema_version must be 1."))
    nodes = document.get("nodes")
    edges = document.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        issues.append(_error("Workflow needs nodes and edges."))
        return issues
    ids: list[str] = []
    id_set: set[str] = set()
    adjacency: dict[str, list[str]] = {}
    triggers = []
    ends = []
    for node in nodes:
        if not isinstance(node, dict):
            issues.append(_error("A node is not an object."))
            continue
        node_id = str(node.get("id") or "")
        if not node_id or node_id in id_set:
            issues.append(_error("Each node needs a unique id."))
            continue
        ids.append(node_id)
        id_set.add(node_id)
        adjacency[node_id] = []
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        kind = data.get("kind")
        if node.get("type") != "cx" or kind not in KINDS:
            issues.append(_error(f'Node "{node_id}" has an unknown kind.'))
            continue
        config = data.get("config") if isinstance(data.get("config"), dict) else {}
        if any(not isinstance(value, str) for value in config.values()):
            issues.append(_error(f'Node "{node_id}" config values must be strings.'))
        if kind == "trigger":
            triggers.append(node)
            if not str(config.get("event") or "").strip():
                issues.append(_error("Trigger needs a starting event."))
            filt = str(config.get("filter") or "").strip()
            if filt:
                _check_expression(issues, filt, "Trigger filter")
        elif kind == "condition":
            _check_expression(
                issues,
                str(config.get("expression") or ""),
                f'"{data.get("label") or node_id}"',
            )
        if kind == "end":
            ends.append(node_id)
    if len(triggers) != 1:
        issues.append(_error("Workflow needs a single trigger node."))
    if not ends:
        issues.append(_error("Workflow needs at least one end node."))
    for edge in edges:
        if not isinstance(edge, dict):
            issues.append(_error("A connection is not an object."))
            continue
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if source not in id_set or target not in id_set:
            issues.append(_error("Some connections reference missing nodes."))
            continue
        adjacency[source].append(target)
    if _has_cycle(adjacency):
        issues.append(_error("Cycle detected."))
    if len(triggers) == 1:
        trigger_id = str(triggers[0].get("id"))
        reachable = _reach(trigger_id, adjacency)
        orphans = [
            node_id
            for node_id in ids
            if node_id != trigger_id and node_id not in reachable
        ]
        if orphans:
            issues.append(
                _warning(f"{len(orphans)} node(s) unreachable from the trigger.")
            )
        if ends and not any(node_id in reachable for node_id in ends):
            issues.append(_error("No end node is reachable from the trigger."))
        for node in nodes:
            if not isinstance(node, dict):
                continue
            node_id = str(node.get("id") or "")
            data = node.get("data") if isinstance(node.get("data"), dict) else {}
            kind = data.get("kind")
            if (
                kind
                and kind != "end"
                and node_id in reachable
                and not adjacency.get(node_id)
            ):
                label = (node.get("data") or {}).get("label") or node_id
                issues.append(_warning(f'"{label}" has no outgoing connection.'))
    if not any(item["severity"] == "error" for item in issues):
        issues.append(_info("No structural problems found in this draft."))
    return issues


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
