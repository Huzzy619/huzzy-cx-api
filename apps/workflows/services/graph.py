"""Structural checks shared with the canvas validator."""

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
        raw_data = node.get("data")
        data: dict = raw_data if isinstance(raw_data, dict) else {}
        kind = data.get("kind")
        if node.get("type") != "cx" or kind not in KINDS:
            issues.append(_error(f'Node "{node_id}" has an unknown kind.'))
            continue
        raw_config = data.get("config")
        config: dict = raw_config if isinstance(raw_config, dict) else {}
        if any(not isinstance(value, str) for value in config.values()):
            issues.append(_error(f'Node "{node_id}" config values must be strings.'))
        if kind == "trigger":
            triggers.append(node)
            event = str(config.get("event") or "").strip()
            if not event:
                issues.append(_error("Trigger needs a starting event."))
            elif event in {"inbound.voice", "inbound.message", "campaign.dial"}:
                # Conversation triggers are valid; channel_scope is checked at bind time. #noqa
                pass
            filt = str(config.get("filter") or "").strip()
            if filt:
                _check_expression(issues, filt, "Trigger filter")
        elif kind == "condition":
            _check_expression(
                issues,
                str(config.get("expression") or ""),
                f'"{data.get("label") or node_id}"',
            )
        elif kind == "agent":
            if not str(config.get("agent_version_id") or "").strip():
                issues.append(
                    _error(
                        f'Agent node "{data.get("label") or node_id}" needs an agent version.'  # noqa
                    )
                )
            channel = str(config.get("channel") or "voice").strip() or "voice"
            if channel not in {"voice", "digital"}:
                issues.append(
                    _error(
                        f'Agent node "{data.get("label") or node_id}" channel must be voice or digital.'  # noqa
                    )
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
    _check_branch_labels(issues, nodes, edges)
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
        labeled: dict[str, set[str]] = {node_id: set() for node_id in ids}
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            source = str(edge.get("source") or "")
            if source in labeled:
                label = str(edge.get("label") or "").strip()
                if label:
                    labeled[source].add(label)
        for node in nodes:
            if not isinstance(node, dict):
                continue
            node_id = str(node.get("id") or "")
            raw_data = node.get("data")
            data: dict = raw_data if isinstance(raw_data, dict) else {}
            kind = data.get("kind")
            raw_config = data.get("config")
            config: dict = raw_config if isinstance(raw_config, dict) else {}
            if (
                kind
                and kind != "end"
                and node_id in reachable
                and not adjacency.get(node_id)
            ):
                label = data.get("label") or node_id
                issues.append(_warning(f'"{label}" has no outgoing connection.'))
            if kind == "agent" and node_id in reachable:
                outs = labeled.get(node_id) or set()
                if "fallback" not in outs and len(adjacency.get(node_id) or []) == 0:
                    issues.append(
                        _error(
                            f'Agent node "{data.get("label") or node_id}" needs a fallback edge.'  # noqa
                        )
                    )
                elif "fallback" not in outs:
                    issues.append(
                        _error(
                            f'Agent node "{data.get("label") or node_id}" needs an outgoing edge labeled fallback.'  # noqa
                        )
                    )
                exit_on = str(config.get("exit_on") or _AGENT_EXIT_DEFAULT)
                for reason in {
                    part.strip() for part in exit_on.split(",") if part.strip()
                }:
                    if reason != "fallback" and reason not in outs:
                        issues.append(
                            _warning(
                                f'Agent node "{data.get("label") or node_id}" declares exit "{reason}" without a matching edge.'  # noqa
                            )
                        )
    if not any(item["severity"] == "error" for item in issues):
        issues.append(_info("No structural problems found in this draft."))
    return issues


def _check_branch_labels(issues: list[dict], nodes: list, edges: list) -> None:
    labels: dict[str, str] = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        if data.get("kind") in BRANCHING_KINDS:
            labels[str(node.get("id") or "")] = str(data.get("label") or node.get("id"))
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
