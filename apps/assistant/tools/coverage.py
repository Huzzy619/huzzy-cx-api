"""How the tool catalogue lines up with the API (ASK-TOOL-20, 21).

- ``coverage_rows`` compares each tool's permission with the permission of the
  page route it mirrors. A tool may be stricter than its route, never laxer.
- ``candidate_rows`` lists the API's operations an engineer could turn into
  tools, with the permission each needs and whether a tool covers it.
"""

import json
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

from django.conf import settings

from apps.assistant.tools import registry
from apps.assistant.tools.exclusions import EXCLUDED, NOT_YET
from apps.assistant.tools.spec import ToolSpec

# Tags that are not things a person does in the console.
SKIPPED_TAGS = frozenset({"auth", "public", "temporal-bridge", "voice-discovery"})


def _skipped(tags: list[str]) -> bool:
    return any(
        tag in SKIPPED_TAGS
        or "internal" in tag
        or "webhook" in tag
        or "callback" in tag
        for tag in tags
    )


def route_permissions(function: Any) -> tuple[str, ...] | None:
    """The permissions ``@require_permission`` checks on a route, or None
    when the route checks in its body."""

    permissions = getattr(function, "required_permissions", None)
    return tuple(permissions) if permissions else None


def mirrored_route(spec: ToolSpec) -> Any:
    if not spec.mirrors:
        return None

    module, _, name = spec.mirrors.rpartition(".")
    return getattr(import_module(module), name, None)


@dataclass(frozen=True)
class CoverageRow:
    tool: str
    domain: str
    permission: str
    own: str
    route: str
    route_permission: str
    status: str  # match | stricter | mismatch | inline | missing | no_route


def coverage_rows() -> list[CoverageRow]:
    """Compare each tool's permission with the route it mirrors.

    ``stricter`` means the tool asks for more than the route and is safe.
    ``mismatch`` means it does not, and could let someone read through Ask Kora
    what the app refuses them.
    """

    rows = []
    for spec in registry.all_tools():
        needs = {p for p in (spec.permission, *spec.also_requires) if p}
        route = mirrored_route(spec)
        checked = route_permissions(route) if route is not None else None

        if not spec.mirrors:
            status = "no_route"
        elif route is None:
            status = "missing"
        elif checked is None:
            status = "inline"
        elif set(checked) == needs:
            status = "match"
        elif set(checked) < needs:
            status = "stricter"
        else:
            status = "mismatch"

        rows.append(
            CoverageRow(
                tool=spec.name,
                domain=spec.domain,
                permission=", ".join(sorted(needs)) or "—",
                own=spec.own_permission or "—",
                route=spec.mirrors or "—",
                route_permission=", ".join(checked or ()) or "—",
                status=status,
            )
        )

    return rows


def failures(rows: list[CoverageRow]) -> list[CoverageRow]:
    return [row for row in rows if row.status in {"mismatch", "missing"}]


def route_index() -> dict[str, Any]:
    """Every API operation's view function, by OpenAPI operation id."""

    from config.api import api

    index = {}
    for _prefix, router in api._routers:
        for path_view in router.path_operations.values():
            for operation in path_view.operations:
                index[api.get_openapi_operation_id(operation)] = operation.view_func

    return index


@dataclass(frozen=True)
class CandidateRow:
    method: str
    path: str
    tier: str
    permission: str
    covered_by: str


def candidate_rows(spec_path: Path | None = None) -> list[CandidateRow]:
    """API operations that a tool could cover, and which tool already does."""

    from apps.integrations.services.sources.discovery import discover_openapi

    path = spec_path or Path(settings.BASE_DIR) / "openapi.json"
    spec = json.loads(path.read_text())
    tags = {
        (method.lower(), url): operation.get("tags") or []
        for url, item in spec.get("paths", {}).items()
        for method, operation in item.items()
        if isinstance(operation, dict)
    }

    routes = route_index()

    covered = {
        tool.mirrors.replace(".", "_"): tool.name
        for tool in registry.all_tools()
        if tool.mirrors
    }

    rows = []
    for found in discover_openapi(spec):
        if _skipped(tags.get((found.http_method.lower(), found.http_path), [])):
            continue
        rows.append(
            CandidateRow(
                method=found.http_method.upper(),
                path=found.http_path,
                tier=str(found.action_tier),
                permission=", ".join(route_permissions(routes.get(found.name)) or ())
                or "in body",
                covered_by=covered.get(found.name, ""),
            )
        )

    return rows


PREFIX = "/api/v1/{organisation_id}"


def _bare(path: str) -> str:
    return path.removeprefix(PREFIX)


def unclassified(candidates: list[CandidateRow]) -> list[str]:
    """Read operations with no tool, no exclusion and no place on the
    backlog (ASK-TOOL-22)."""

    known = EXCLUDED.keys() | NOT_YET.keys()
    return [
        row.path
        for row in candidates
        if row.tier == "read" and not row.covered_by and _bare(row.path) not in known
    ]


def stale_exclusions(candidates: list[CandidateRow]) -> list[str]:
    """Entries that name no read operation, or one a tool now covers."""

    open_reads = {
        _bare(row.path)
        for row in candidates
        if row.tier == "read" and not row.covered_by
    }
    return sorted((EXCLUDED.keys() | NOT_YET.keys()) - open_reads)


def markdown(rows: list[CoverageRow], candidates: list[CandidateRow]) -> str:
    """The coverage report as the Markdown page kept with the research notes."""

    reads = [row for row in candidates if row.tier == "read"]
    covered_reads = {row.path for row in reads if row.covered_by}
    lines = [
        "# Ask Kora — tool coverage",
        "",
        "Generated by `python manage.py assistant_tool_coverage --markdown "
        "../research/ask-kora/coverage.md`. Do not edit by hand.",
        "",
        f"{len(rows)} tools. Ask Kora covers {len(covered_reads)} of the "
        f"{len(reads)} read operations in the API (internal, webhook and auth "
        "routes left out).",
        "",
        "Status: **match** same permission as the route; **stricter** the tool "
        "needs more than the route; **inline** the route checks permissions in "
        "its body; **no_route** an Ask Kora-only read.",
        "",
        "| Tool | Domain | Permission | Own-records permission | Route | "
        "Route permission | Status |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]

    for row in rows:
        route = f"`{row.route}`" if row.route != "—" else "—"
        lines.append(
            f"| `{row.tool}` | {row.domain} | {row.permission} | {row.own} | "
            f"{route} | {row.route_permission} | {row.status} |"
        )

    lines += [
        "",
        "## Read operations not yet covered",
        "",
        "| Method | Path | Permission | Next slice |",
        "| --- | --- | --- | --- |",
    ]
    for row in reads:
        if not row.covered_by:
            path = _bare(row.path)
            if path in EXCLUDED:
                continue

            lines.append(
                f"| {row.method} | `{row.path}` | {row.permission} | "
                f"{NOT_YET.get(path, 'Not classified')} |"
            )

    lines += [
        "",
        "## Left out on purpose",
        "",
        "| Path | Why |",
        "| --- | --- |",
    ]
    for path, reason in EXCLUDED.items():
        lines.append(f"| `{path}` | {reason} |")

    return "\n".join(lines) + "\n"
