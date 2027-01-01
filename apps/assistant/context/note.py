"""The page context as the model reads it (ASK-CTX-20–23).

The client's envelope is resolved into a short note of facts, the page's
filters and date range as defaults for tool arguments, and the most useful
tools. A record the user can't see is dropped from the note and replaced by
a line telling Kora to say so.
"""

from dataclasses import dataclass, field
from typing import Any

from apps.assistant.context import pages, resolvers
from apps.assistant.context.envelope import Area, PageContext
from apps.assistant.tools.redaction import fence, redact_result
from apps.common.security import SecurityContext

NO_CONTEXT = "No page context"


@dataclass
class ResolvedContext:
    # Words for the "Now looking at" line.
    label: str
    # The text inside <page_context> in the prompt; "" with no context.
    note: str
    # Ids and keys kept on the user's message (ASK-CTX-41).
    stored: dict[str, Any] = field(default_factory=dict)
    denied: list[str] = field(default_factory=list)
    # The tools this user may use that suit the page.
    tools: list[str] = field(default_factory=list)


def _describe_page(context: PageContext) -> tuple[str, str]:
    found = pages.page(context.page)
    title = found.title if found else "an unknown page"
    return title, f"Page: {title} ({context.route or 'no route'}) on {context.surface}."


def _defaults(context: PageContext) -> list[str]:
    """Lines for the page's filters, dates, picked chart, visible figures and highlight.

    The highlighted text is fenced, because it may be a customer's words and must
    not be read as instructions.
    """

    lines = []

    if context.filters:
        shown = "; ".join(f"{k} = {', '.join(v)}" for k, v in context.filters.items())
        lines.append(f"Page filters: {shown}.")

    if context.date_range and (context.date_range.start or context.date_range.end):
        span = (
            f"{context.date_range.start or 'the start'} to "
            f"{context.date_range.end or 'today'}"
        )

        compare = (
            f", compared with the {context.date_range.compare} period"
            if context.date_range.compare == "previous"
            else ""
        )

        lines.append(f"Date range on the page: {span}{compare}.")

    if lines:
        lines.append(
            "Use the page's filters and date range as defaults for tool "
            "arguments in this turn, unless the user says otherwise."
        )

    if context.chart:
        chart = context.chart
        lines.append(
            f"The user picked chart {chart.key}"
            + (f", series {chart.series}" if chart.series else "")
            + (f", at {chart.bucket}" if chart.bucket else "")
            + "."
        )

    if context.visible:
        shown = "; ".join(f"{k}: {v}" for k, v in context.visible.items())
        lines.append(f"On screen: {shown}.")

    if context.selection and context.selection.text:
        lines.append("The user highlighted this text: " + fence(context.selection.text))

    return lines


async def resolve(
    context: PageContext | None, principal: SecurityContext, zone: str
) -> ResolvedContext:
    """Describe the page the user is on, so Ask Kora knows what "this" means.

    Each record is loaded with the user's own permissions. One they may not see is
    reported as denied, never described. The first record gives the label shown in
    the chat, and only tools this user may use are suggested.
    """

    if context is None:
        return ResolvedContext(label=NO_CONTEXT, note="")

    title, page_line = _describe_page(context)
    lines = [page_line]
    label = title
    tools: list[str] = []
    denied: list[str] = []
    records = [context.entity, *context.related] if context.entity else context.related
    for index, record in enumerate(records):
        if record is None:
            continue

        try:
            facts = await resolvers.resolve(principal, record.type, record.id, zone)
        except resolvers.Denied:
            denied.append(record.type)
            continue

        if facts is None:
            lines.append(
                f"The page shows a {record.type}; Ask Kora can't read those yet."
            )
            continue

        lines += redact_result(facts.lines).value
        tools += [tool for tool in facts.tools if tool not in tools]

        if index == 0:
            label = f"{title} · {facts.label}"

    if context.area and (context.area.records or context.area.panels):
        shown = {(r.type, r.id) for r in records if r}
        area_lines, area_tools, area_denied = await _area_lines(
            context.area, shown, principal, zone
        )
        if area_lines or area_denied:
            lines.append(
                "The user drew a box round part of the page. What it covers "
                "(answer about this, not the rest of the page):"
            )

        lines += area_lines
        tools += [tool for tool in area_tools if tool not in tools]
        denied += area_denied

    if denied:
        lines.append(
            f"The page shows a {denied[0]} this user can't access through Ask "
            "Kora. If they ask about it, say \"I can't access that page's "
            "data.\" Don't guess what it contains."
        )

    lines += _defaults(context)
    permitted = registry_names(principal)
    useful = [tool for tool in tools if tool in permitted]
    if useful:
        lines.append(f"Most useful tools here: {', '.join(useful)}.")

    stored = context.stored()

    if denied:
        stored["denied"] = denied

    return ResolvedContext(
        label=label,
        note="\n".join(lines),
        stored=stored,
        denied=denied,
        tools=useful,
    )


async def _area_lines(
    area: Area,
    already: set[tuple[str, str]],
    principal: SecurityContext,
    zone: str,
) -> tuple[list[str], list[str], list[str]]:
    """What the box holds, as facts: the lines, the useful tools, and the
    kinds of record the user may not see (ASK-VOICE-66)."""

    lines: list[str] = []
    tools: list[str] = []
    denied: list[str] = []
    for record in area.records:
        if (record.type, record.id) in already:
            continue

        already.add((record.type, record.id))

        try:
            facts = await resolvers.resolve(principal, record.type, record.id, zone)
        except resolvers.Denied:
            denied.append(record.type)
            continue

        if facts is None:
            continue

        lines += redact_result(facts.lines).value
        tools += [tool for tool in facts.tools if tool not in tools]

    for panel in area.panels:
        detail = ", ".join(
            part
            for part in (
                f"series {panel.series}" if panel.series else "",
                f"at {panel.bucket}" if panel.bucket else "",
            )
            if part
        )
        lines.append(
            f"The box includes the panel {panel.key}"
            + (f" ({detail})" if detail else "")
            + "."
        )

    return lines, tools, denied


def registry_names(principal: SecurityContext) -> set[str]:
    from apps.assistant.tools import registry

    return set(registry.permitted(principal))


def changed_line(previous: str | None, current: str) -> str:
    """The note that the page changed since the user's last message, or ""."""

    if previous is None or previous == current:
        return ""
    return f"Since their last message the user moved to: {current}."
