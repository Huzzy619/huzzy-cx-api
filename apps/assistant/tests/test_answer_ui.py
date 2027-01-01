"""AK04 rich answers: the shared fixtures conform to the catalog, every tool
result builds valid surfaces, what the model writes is sanitised, and a whole
turn shows a server-built chart with "How I got this". No database."""

import json
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from apps.assistant.agent import make_agent
from apps.assistant.genui import sanitize, select, surfaces
from apps.assistant.genui.catalog import CatalogError, validate_components
from apps.assistant.graph import build_shown, offer
from apps.assistant.services.runs.history import provenance_by_question, thread_messages
from apps.assistant.services.runs.projection import answer_extras
from apps.assistant.tests.fakes import (
    BY_AGENT,
    ScriptedModel,
    collect,
    render_ui_operations,
    run_input,
    running_as,
    scripted_graph,
    stub_agent_figures,
    tool_call,
)
from apps.assistant.tools import provenance

pytestmark = pytest.mark.unit

FIXTURES = json.loads(
    (Path(surfaces.__file__).with_name("catalog.fixtures.json")).read_text()
)

WINDOW = {"from": "2026-11-14T00:00:00+01:00", "to": "2026-12-14T10:00:00+01:00"}
INTERACTION = {
    "id": "00000000-0000-4000-8000-000000000001",
    "channel": "voice",
    "direction": "inbound",
    "status": "completed",
    "queue": "Billing",
    "customer": "Ada Obi",
    "started_at": "2026-12-14T09:12:00+00:00",
    "ended_at": None,
    "disposition": None,
}
AGENT = {
    "id": "00000000-0000-4000-8000-000000000010",
    "name": "Tobi Adeyemi",
    "team": "Billing",
    "status": "available",
    "languages": ["en"],
    "max_concurrent_voice": 1,
    "max_concurrent_chats": 3,
}
QUEUE = {
    "id": "00000000-0000-4000-8000-000000000020",
    "name": "Billing",
    "contact_centre": "Lagos",
    "routing_strategy": "longest_idle",
    "max_wait_seconds": 300,
    "overflow_action": "voicemail",
    "overflow_queue": None,
    "active": True,
}
SUMMARY = {
    "conversations": 120,
    "finished": 110,
    "ai_resolved_rate": 71.2,
    "escalated_rate": 18.4,
    "abandoned_rate": 3.0,
    "human_resolved_rate": 90.0,
    "avg_handle_seconds": 252.0,
    "quality_score": None,
    "quality_scored": 0,
    "credits_used": None,
}
# A realistic result for every tool that offers surfaces.
LIVE_CALL = {
    "interaction_id": "i-1",
    "customer": "Chidi Customer",
    "queue": "Billing",
    "channel": "voice",
    "status": "in_progress",
    "started_at": "2026-12-14T09:10:00+00:00",
    "elapsed_seconds": 390,
    "handled_by": "ai",
    "agent_name": None,
    "summary": {
        "lines": ["Charged twice.", "Asked for a manager."],
        "sentiment": "negative",
        "trend": "worsening",
    },
    "signals": [
        {"key": "asks_for_person", "reason": "Customer asked for a person", "weight": 3}
    ],
    "attention": 3,
}

SAMPLES = {
    "analytics_summary": WINDOW
    | {
        "current": SUMMARY,
        "previous": SUMMARY,
        "delta": {key: 0 for key in SUMMARY} | {"escalated_rate": -1.5},
    },
    "analytics_series": WINDOW
    | {
        "conversations": [3, 0, 5],
        "ai_resolved_rate": [66.7, None, 80.0],
        "escalated_rate": [33.3, None, 20.0],
    },
    "analytics_escalation_reasons": WINDOW
    | {
        "items": [
            {
                "key": "billing",
                "label": "Billing dispute",
                "count": 4,
                "example": "Charged twice",
                "interaction_ids": [],
            }
        ]
    },  # fmt: skip
    "analytics_by_agent": WINDOW | {"items": BY_AGENT},
    "analytics_by_version": WINDOW
    | {
        "items": [
            {
                "version_id": "v-2",
                "version": 2,
                "conversations": 9,
                "ai_resolved_rate": 70.0,
                "escalated_rate": 10.0,
            }
        ]
    },  # fmt: skip
    "analytics_tool_errors": WINDOW
    | {
        "items": [
            {"tool": "lookup_order", "calls": 10, "failed": 2, "error_rate": 20.0}
        ]
    },  # fmt: skip
    "search_interactions": {"items": [INTERACTION] * 7, "showing": 7, "limit": 20},
    "get_interaction": INTERACTION | {"summary": "Refund issued."},
    "team_roster": {"items": [AGENT, AGENT | {"id": "x-2", "name": "Bola"}]},
    "resolve_person": {"items": [AGENT]},
    "agent_profile": AGENT,
    "agent_activity_today": {
        "agent": "Tobi Adeyemi",
        "since": "2026-12-14T00:00:00+01:00",
        "current_state": "available",
        "current_since": None,
        "minutes_by_state": {"available": 120, "on_break": 15},
    },
    "list_queues": {"items": [QUEUE, QUEUE | {"id": "q-2", "name": "Support"}]},
    "resolve_queue": {"items": [QUEUE]},
    "queue_config": QUEUE,
    "metrics_query": WINDOW
    | {
        "metrics": ["escalated_rate", "conversations"],
        "current": {"escalated_rate": 18.4, "conversations": 120},
        "previous": {"escalated_rate": 12.0, "conversations": 100},
        "delta": {"escalated_rate": 6.4, "conversations": 20},
        "group_by": "channel",
        "groups": [
            {
                "key": "voice",
                "label": "Voice",
                "conversations": 80,
                "escalated_rate": 22.0,
            },
            {
                "key": "chat",
                "label": "Chat",
                "conversations": 40,
                "escalated_rate": 11.1,
            },
        ],
        "group_count": 2,
    },  # fmt: skip
    "semantic_search_interactions": WINDOW
    | {
        "query": "charged twice",
        "found_by": "keyword",
        "quotes_allowed": True,
        "items": [
            {
                "n": 1,
                "interaction_id": INTERACTION["id"],
                "channel": "voice",
                "customer": "Ada Obi",
                "queue": "Billing",
                "started_at": "2026-12-14T09:12:00+00:00",
                "status": "completed",
                "kind": "transcript",
                "t_start": 42.0,
                "t_end": 61.0,
                "t_match": 47.5,
                "text": "<customer_content>\nAgent: How can I help?\n"
                "Customer: I was charged twice for December.\n</customer_content>",
            },
            {
                "n": 2,
                "interaction_id": INTERACTION["id"],
                "channel": "voice",
                "customer": "Ada Obi",
                "queue": "Billing",
                "started_at": "2026-12-14T09:12:00+00:00",
                "status": "completed",
                "kind": "summary",
                "t_start": None,
                "t_end": None,
                "text": "<customer_content>\nDouble charge refunded.\n"
                "</customer_content>",
            },
        ],
    },  # fmt: skip
    "change_events": WINDOW
    | {
        "items": [
            {
                "at": "2026-12-10T08:00:00+00:00",
                "kind": "ai_agent_published",
                "title": "Billing agent version 4 published",
                "ref": {"type": "voice_agent", "id": "va-1"},
            }
        ],
        "total": 1,
    },  # fmt: skip
    "find_customer": {
        "items": [{"id": "c-1", "name": "Ada Obi", "reference": "REF-1042"}],
        "showing": 1,
    },
    "get_customer_history": {
        "customer": {"id": "c-1", "name": "Ada Obi", "reference": None},
        "items": [INTERACTION | {"summary": "Refund issued."}],
        "showing": 1,
    },
    "live_interaction": LIVE_CALL
    | {
        "live": True,
        "recent_lines": [
            {"speaker": "Customer", "text": "I want to speak to a manager.", "at": 40}
        ],
        "as_of": "2026-12-14T09:16:30+00:00",
    },
    "floor_snapshot": {
        "kpis": {
            "waiting": 2,
            "oldest_wait_seconds": 185,
            "service_level": 82,
            "abandoned_today": 3,
            "ai_live": 4,
            "people_live": 1,
        },
        "live": [LIVE_CALL, LIVE_CALL | {"interaction_id": "i-2", "signals": []}],
        "live_count": 2,
        "needs_attention": 1,
        "as_of": "2026-12-14T09:16:30+00:00",
    },
    "queue_status": {
        "id": "q-1",
        "name": "Billing",
        "waiting": 2,
        "oldest_wait_seconds": 185,
        "target_wait_seconds": 120,
        "service_level": 82,
        "abandoned_today": 3,
        "as_of": "2026-12-14T09:16:30+00:00",
    },
    "agent_presence": {
        "items": [
            {
                "id": "a-1",
                "name": "Ada Obi",
                "presence": "available",
                "live_conversations": 0,
            },
            {
                "id": "a-2",
                "name": "Tunde Bello",
                "presence": "busy",
                "live_conversations": 1,
            },
        ],
        "as_of": "2026-12-14T09:16:30+00:00",
    },
    # AK09.
    "list_campaigns": {
        "items": [
            {
                "id": "c-1",
                "name": "Renewals",
                "status": "running",
                "purpose": "service",
                "scheduled_start": None,
                "created_at": "2026-12-01T09:00:00+00:00",
            }
        ]
    },
    "campaign_stats": {
        "id": "c-1",
        "name": "Renewals",
        "status": "running",
        "totals": {
            "dialed": 120,
            "connected": 80,
            "completed": 70,
            "failed": 10,
            "abandoned": 5,
            "opted_out": 2,
        },
        "connect_rate": 66.7,
        "items": [
            {
                "day": "2026-12-13",
                "dialed": 60,
                "connected": 40,
                "completed": 35,
                "failed": 5,
                "abandoned": 2,
                "opted_out": 1,
            },
            {
                "day": "2026-12-12",
                "dialed": 60,
                "connected": 40,
                "completed": 35,
                "failed": 5,
                "abandoned": 3,
                "opted_out": 1,
            },
        ],
    },
    "list_voice_agents": {
        "items": [
            {
                "id": "v-1",
                "name": "Support",
                "status": "active",
                "active_version_id": "x",
            }
        ]
    },
    "voice_agent_versions": {
        "agent": "Support",
        "items": [
            {
                "id": "x",
                "version": 3,
                "status": "published",
                "live": True,
                "published_at": "2026-12-10T09:00:00+00:00",
                "published_by": "Ada Obi",
                "tests_passed": 9,
                "tests_total": 10,
            }
        ],
    },
    "suite_results": {
        "agent": "Support",
        "items": [
            {
                "id": "r-1",
                "version": 3,
                "status": "completed",
                "passed": 9,
                "failed": 1,
                "critical_failed": 0,
                "total": 10,
                "at": "2026-12-10T09:00:00+00:00",
            }
        ],
    },
    "wallet_balance": {
        "balance": 5200,
        "low_balance": False,
        "low_balance_threshold": 1000,
        "period_start": "2026-12-01T00:00:00+00:00",
        "usage": [],
    },
    "credit_forecast": {
        "balance": 5200,
        "burn_per_day": 130.0,
        "days_left": 40,
        "run_out_date": "2027-01-23",
        "method": "Average credits used per day over the last 14 days.",
    },
    "usage_breakdown": WINDOW
    | {
        "items": [{"reason": "cloud_sim_settle", "label": "Cloud sim", "credits": 90}],
        "wallet_credits": 90,
        "ask_kora_by_day": [
            {"day": "2026-12-13", "credits": 4},
            {"day": "2026-12-14", "credits": 6},
        ],
        "ask_kora_credits": 10,
    },
    "invoices": {
        "available": True,
        "items": [
            {
                "id": "i-1",
                "number": "INV-001",
                "issued_on": "2026-12-01",
                "amount_cents": 1500000,
                "currency": "NGN",
                "payment_status": "succeeded",
                "file_url": "",
            }
        ],
    },
    "pending_approvals": {
        "items": [
            {
                "id": "a-1",
                "what": "Refund",
                "amount": "5000",
                "currency": "NGN",
                "requested_by": "Tunde Bello",
                "via_ask_kora": False,
                "awaiting_me": True,
                "roles": ["admin"],
                "expires_at": "2026-12-15T09:00:00+00:00",
            }
        ]
    },
    "audit_search": WINDOW
    | {
        "items": [
            {
                "at": "2026-12-13T09:00:00+00:00",
                "who": "Ada Obi",
                "action": "voice_agent.published",
                "record": "voice_agent",
                "record_id": "v-1",
            }
        ]
    },
    "my_notifications": {
        "items": [
            {
                "id": "n-1",
                "title": "Queue SLA breached",
                "body": "",
                "read": False,
                "at": "2026-12-14T08:00:00+00:00",
            }
        ]
    },
}


# Shared fixtures (ASK-MOB-13) -------------------------------------------------


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_every_shared_fixture_is_a_valid_component(name):
    fixture = FIXTURES[name]

    (operation,) = surfaces.surface(
        [surfaces.Piece(fixture["component"], fixture["props"])]
    )

    assert (
        operation["createSurface"]["components"][0]["component"] == fixture["component"]
    )


def test_every_catalog_component_but_stack_has_a_fixture():
    from apps.assistant.genui.catalog import load_catalog

    components = set(load_catalog()["components"]) - {"Stack"}
    assert components <= {fixture["component"] for fixture in FIXTURES.values()}


# Builders per tool (ASK-UI §4) ---------------------------------------------------


def test_every_tool_that_offers_surfaces_has_a_sample():
    assert set(select.CANDIDATES) == set(SAMPLES)


@pytest.mark.parametrize("tool", sorted(SAMPLES))
def test_every_candidate_builds_a_valid_surface(tool):
    candidates = select.candidates_for(tool, SAMPLES[tool], {"view": "escalated"})

    assert candidates, f"{tool} offers nothing"

    for candidate in candidates:
        piece = candidate.build(SAMPLES[tool], {}, candidate.title or "Title", "call-1")
        (operation,) = surfaces.surface([piece])
        assert operation["createSurface"]["dataModel"]["p0"]


def test_the_agent_bar_chart_has_the_tools_figures_and_its_source():
    candidate = select.find(
        "analytics_by_agent", SAMPLES["analytics_by_agent"], {}, "escalated_chart"
    )
    assert candidate is not None

    piece = candidate.build(
        SAMPLES["analytics_by_agent"], {}, candidate.title, "call-9"
    )

    assert piece.component == "Chart"
    assert piece.props["kind"] == "bar"
    assert piece.props["source"] == "call-9"
    points = piece.props["series"][0]["points"]
    assert points == [
        {"x": "Billing agent", "y": 25.0},
        {"x": "Support agent", "y": 12.5},
        # No finished conversations: no rate, never a made-up zero.
        {"x": "Sales agent", "y": None},
    ]


def test_many_agents_get_a_table_instead_of_bars():
    many = {"items": [BY_AGENT[0] | {"agent_id": f"a-{i}"} for i in range(13)]}

    kinds = [c.kind for c in select.candidates_for("analytics_by_agent", many, {})]

    assert kinds == ["table"]


def test_empty_results_offer_nothing():
    assert select.candidates_for("search_interactions", {"items": []}, {}) == []
    assert select.candidates_for("get_current_time", {"now": "x"}, {}) == []


# Conversation intelligence (AK05) ----------------------------------------------


def test_a_cited_excerpt_shows_the_matching_line_and_plays_from_its_start():
    data = SAMPLES["semantic_search_interactions"]
    offered = select.candidates_for("semantic_search_interactions", data, {})
    # Summaries aren't quotes: one excerpt, plus the list of conversations.
    assert [c.kind for c in offered] == ["excerpt_1", "list"]

    piece = offered[0].build(data, {}, "", "call-3")

    assert piece.component == "TranscriptExcerpt"
    assert piece.props["citation"] == 1
    # Plays from the line that matched, not from the excerpt's first line.
    assert piece.props["startSeconds"] == 47.5
    assert piece.props["lines"] == [
        {"speaker": "Agent", "text": "How can I help?"},
        {"speaker": "Customer", "text": "I was charged twice for December."},
    ]
    assert piece.props["highlight"] == 1


def test_an_excerpt_keeps_eight_lines_around_the_match():
    text = "\n".join(f"Agent: line {i}" for i in range(20)) + "\nCustomer: refund"
    lines, highlight = select.excerpt_lines(f"Customer: x\n{text}", "refund please")

    assert len(lines) == select.EXCERPT_LINES
    assert highlight is not None and lines[highlight]["text"] == "refund"


def test_the_found_conversations_are_listed_once_each():
    data = SAMPLES["semantic_search_interactions"]
    candidate = select.find("semantic_search_interactions", data, {}, "list")
    assert candidate is not None

    piece = candidate.build(data, {}, candidate.title, "call-3")

    assert [item["interactionId"] for item in piece.props["items"]] == [
        INTERACTION["id"]
    ]


def test_metrics_by_channel_chart_each_metric_and_compare_in_a_row():
    data = SAMPLES["metrics_query"]
    kinds = [c.kind for c in select.candidates_for("metrics_query", data, {})]
    assert kinds == ["figures", "escalated_rate_chart", "conversations_chart", "table"]

    row = select.find("metrics_query", data, {}, "figures")
    assert row is not None
    items = row.build(data, {}, "", "call-4").props["items"]
    assert items[0] == {
        "label": "Escalated",
        "value": "18.4%",
        "delta": "+6.4 pts",
        "trend": "up",
        "good": False,
    }


def _by_day(kind):
    data = SAMPLES["metrics_query"] | {
        "group_by": "day",
        "from": "2026-12-05T10:00:00+01:00",
        "to": "2026-12-09T00:00:00+01:00",
        "group_count": 2,
        "groups": [
            {"key": k, "label": k, "conversations": n, "escalated_rate": rate}
            for k, n, rate in (("2026-12-06", 3, 0.0), ("2026-12-08", 16, 12.5))
        ],
    }

    chart = select.find("metrics_query", data, {}, kind)
    assert chart is not None
    props = chart.build(data, {}, "", "call-4").props
    assert props["kind"] == "line"

    return [(point["x"], point["y"]) for point in props["series"][0]["points"]]


def test_metrics_by_day_are_a_line_chart_with_the_quiet_days():
    assert _by_day("conversations_chart") == [
        ("5 Dec", 0),
        ("6 Dec", 3),
        ("7 Dec", 0),
        ("8 Dec", 16),
    ]
    # No conversations means no rate, not a rate of zero.
    assert [y for _, y in _by_day("escalated_rate_chart")] == [None, 0.0, None, 12.5]


def test_one_metric_without_a_comparison_is_a_sentence():
    data = {
        "metrics": ["escalated_rate"],
        "current": {"escalated_rate": 18.4},
        "from": WINDOW["from"],
        "to": WINDOW["to"],
    }

    assert select.candidates_for("metrics_query", data, {}) == []


def test_every_tool_label_reads_in_the_past_tense_in_how_i_got_this():
    from apps.assistant.tools import registry

    for item in registry.all_tools():
        assert provenance.past_label(item.label) != item.label, item.name


def test_series_labels_are_days_or_hours():
    days = select.bucket_labels(WINDOW["from"], WINDOW["to"], 3)
    hours = select.bucket_labels(
        "2026-12-14T00:00:00+00:00", "2026-12-14T12:00:00+00:00", 3
    )

    assert days[0] == "14 Nov"
    assert hours == ["00:00", "04:00", "08:00"]


def test_summary_row_colours_a_falling_escalation_rate_as_good():
    piece = select.find(
        "analytics_summary", SAMPLES["analytics_summary"], {}, "stat_row"
    ).build(SAMPLES["analytics_summary"], {}, "", "call-1")  # type: ignore[union-attr]

    escalated = next(i for i in piece.props["items"] if i["label"] == "Escalated")
    assert escalated == {
        "label": "Escalated",
        "value": "18.4%",
        "delta": "-1.5 pts",
        "trend": "down",
        "good": True,
    }


def test_a_stack_of_pieces_is_one_surface_with_children():
    (operation,) = surfaces.surface(
        [
            surfaces.Piece("Markdown", {"text": "Hi"}),
            surfaces.Piece("Callout", {"tone": "info", "text": "Note"}),
        ]
    )

    components = operation["createSurface"]["components"]
    assert components[0] == {
        "id": "root",
        "component": "Stack",
        "gap": "md",
        "children": ["p0", "p1"],
    }

    assert components[1]["text"] == {"@path": "/p0/text"}


def test_a_piece_that_breaks_the_catalog_is_rejected():
    with pytest.raises(CatalogError):
        surfaces.surface([surfaces.Piece("Chart", {"title": "x", "kind": "pie"})])
    with pytest.raises(CatalogError, match="unknown prop"):
        validate_components(
            [{"id": "root", "component": "Markdown", "text": "x", "html": "<b>"}]
        )


# What the model writes (ASK-UI-03) ------------------------------------------------

KNOWN = {"c1", "c2"}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "show c1",
        {},
        {"parts": []},
        {"parts": [{"candidate": "c9"}]},
        {"parts": [{"candidate": 1}]},
        {"parts": "c1"},
        {"parts": [{"candidate": "c9"}, {"candidate": "c1", "title": 5}]},
        {"operations": [{"createSurface": {"components": []}}]},
    ],
)
def test_malformed_show_calls_leave_the_answer_as_text(raw):
    assert sanitize.read_show(raw, KNOWN) is None


def test_titles_and_notes_lose_markup_and_are_cut_short():
    request = sanitize.read_show(
        {
            "parts": [
                {
                    "candidate": "c1",
                    "title": "<script>alert(1)</script>Escalations\u0007 by   agent",
                },
                {"candidate": "c1"},
                {"candidate": "c9"},
                {"candidate": "c2", "title": "x" * 200},
            ],
            "note": {"tone": "limit", "text": "<b>Own</b> records only"},
        },
        KNOWN,
    )

    assert request is not None
    assert request.parts[0] == ("c1", "alert(1)Escalations by agent")
    assert request.parts[1][0] == "c2"
    assert len(request.parts[1][1] or "") == sanitize.TITLE_LIMIT
    assert request.dropped == ["c1", "c9"]
    assert request.note == ("limit", "Own records only")


def test_extra_parts_and_a_bad_note_are_dropped_not_the_call():
    request = sanitize.read_show(
        {
            "parts": [{"candidate": "c1"}, {"candidate": "c2"}, {"candidate": "c1"}],
            "note": {"tone": "shout", "text": "x"},
        },
        KNOWN,
    )

    assert request is not None
    assert [part for part, _ in request.parts] == ["c1", "c2"]
    assert request.note is None


def _offered(tool: str):
    candidates: dict = {}
    data = SAMPLES[tool]
    line = offer(tool, "call-1", data, {}, candidates)
    lookups = {"call-1": {"tool": tool, "args": {}, "data": data}}

    return line, lookups, candidates


def test_the_model_is_told_the_candidates_by_id():
    line, _, candidates = _offered("analytics_by_agent")

    assert line.startswith("\nSurfaces you can show with `show`: c1: bar chart")
    assert list(candidates) == ["c1", "c2", "c3", "c4"]
    assert candidates["c4"]["kind"] == "table"


def test_show_builds_the_chosen_surfaces_with_a_note():
    _, lookups, candidates = _offered("analytics_by_agent")

    operations, told = build_shown(
        {
            "parts": [{"candidate": "c1", "title": "Who escalates most"}],
            "note": {"tone": "info", "text": "Simulated calls left out."},
        },
        lookups,
        candidates,
    )

    assert operations is not None
    data = operations[0]["createSurface"]["dataModel"]
    assert data["p0"]["title"] == "Who escalates most"
    assert data["p1"] == {"tone": "info", "text": "Simulated calls left out."}
    assert told.startswith("Shown to the user: bar chart of escalation rate")


def test_show_without_its_lookup_shows_nothing():
    _, _, candidates = _offered("analytics_by_agent")

    operations, told = build_shown({"parts": [{"candidate": "c1"}]}, {}, candidates)

    assert operations is None
    assert "Answer in text" in told


def test_a_surface_the_catalog_rejects_is_not_shown():
    _, lookups, candidates = _offered("analytics_by_agent")
    # Data that no longer fits the catalog (a name that isn't text).
    lookups["call-1"]["data"] = {"items": [BY_AGENT[0] | {"name": 7}]}

    operations, told = build_shown(
        {"parts": [{"candidate": "c1"}]}, lookups, candidates
    )

    assert operations is None
    assert told == "Nothing was shown: the surface couldn't be built. Answer in text."


# A whole turn ------------------------------------------------------------------


def test_provenance_labels_read_as_done():
    assert provenance.past_label("Comparing AI agents") == "Compared AI agents"
    assert provenance.past_label("Looking up queues") == "Looked up queues"
    assert provenance.past_label("Odd label") == "Odd label"


async def test_a_turn_shows_a_server_built_chart_with_how_i_got_this(monkeypatch):
    stub_agent_figures(monkeypatch)
    lookup = tool_call("analytics_by_agent", {"period": "last_30_days"})
    show = tool_call("show", {"parts": [{"candidate": "c1"}]})
    model = ScriptedModel(
        responses=[
            lookup,
            show,
            AIMessage(content="The billing agent escalates most.", id="answer-1"),
        ],
        calls=[],
    )

    agent = make_agent(scripted_graph(model))

    with running_as("owner") as run:
        events = await collect(
            agent.clone(),
            run_input(
                "Escalation rate by agent last 30 days",
                thread_id="ui-1",
                tools=[
                    {"name": "render_ui", "description": "x", "parameters": {}},
                    {"name": "choose", "description": "Ask", "parameters": {}},
                ],
            ),
        )

    # The model never gets the runtime's render_ui; it gets show once there
    # is something to show.
    bound = [
        getattr(tool, "name", None) or tool["function"]["name"]
        for tool in model.bound_tools
    ]
    assert "render_ui" not in bound
    assert "choose" in bound and "show" in bound
    # The lookup told the model what it could show.
    result = model.calls[1][-1]
    assert isinstance(result, ToolMessage)
    assert "c1: bar chart of escalation rate per AI agent" in str(result.content)

    (operation,) = render_ui_operations(events)
    data = operation["createSurface"]["dataModel"]["p0"]
    assert data["kind"] == "bar"
    assert data["source"] == lookup.tool_calls[0]["id"]
    assert [p["y"] for p in data["series"][0]["points"]] == [25.0, 12.5, None]

    (event,) = [e for e in events if e.type == "CUSTOM" and e.name == "kora.provenance"]
    assert event.value["label"] == "Compared AI agents"
    assert event.value["count"] == 3
    assert event.value["excludes_simulations"] is True
    assert event.value["start"] and event.value["end"]

    state = await agent.graph.aget_state({"configurable": {"thread_id": "ui-1"}})
    values = state.values
    question = next(m.id for m in values["messages"] if isinstance(m, HumanMessage))
    assert provenance_by_question(values)[question][0]["id"] == event.value["id"]
    # History puts the surface back right after the show call's result.
    history = thread_messages(values)
    roles = [m["role"] for m in history]
    assert roles[roles.index("activity") - 1] == "tool"
    # The answer row keeps what was shown and looked up.
    extras = answer_extras(values)["answer-1"]
    assert extras["a2ui"][0][0]["createSurface"]["dataModel"]["p0"]["kind"] == "bar"
    assert extras["provenance"][0]["tool"] == "analytics_by_agent"
    assert {"tool": "show", "status": "ok"} in run.tool_calls


async def test_a_new_question_cannot_show_the_last_answers_lookups(monkeypatch):
    stub_agent_figures(monkeypatch)

    model = ScriptedModel(
        responses=[
            tool_call("analytics_by_agent", {}),
            AIMessage(content="Billing escalates most."),
            tool_call("show", {"parts": [{"candidate": "c1"}]}),
            AIMessage(content="I can look that up again."),
        ],
        calls=[],
    )

    agent = make_agent(scripted_graph(model))

    with running_as("owner"):
        await collect(agent.clone(), run_input("Compare AI agents", thread_id="ui-2"))
        events = await collect(agent.clone(), run_input("Chart it", thread_id="ui-2"))

    assert render_ui_operations(events) == []
    told = model.calls[-1][-1]
    assert "no usable candidate ids" in str(told.content)


def test_a_clarifying_question_left_unanswered_gets_a_result_for_the_model():
    from apps.assistant.graph import UNANSWERED, model_messages

    asked = AIMessage(
        content="", tool_calls=[{"id": "ask-1", "name": "choose", "args": {}}]
    )
    messages = [
        HumanMessage(content="calls?"),
        asked,
        HumanMessage(content="never mind"),
    ]

    kept = model_messages(messages)

    assert [type(m).__name__ for m in kept] == [
        "HumanMessage",
        "AIMessage",
        "ToolMessage",
        "HumanMessage",
    ]

    assert kept[2].content == UNANSWERED
    # An answered call is left as it is.
    answered = [*messages[:2], ToolMessage(content="today", tool_call_id="ask-1")]
    assert model_messages(answered) == answered
