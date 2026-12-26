"""The pages Ask Kora knows (ASK-CTX-03), shared with both clients.

Each page has a stable key, the record types it can show, up to three
suggested first questions and three follow-ups (ASK-UX-16), and the frontend
tools it registers (ASK-CTX-25). ``export_assistant_pages`` writes this
registry as ``assistant-pages.json`` for the web and mobile apps.

A suggestion that needs a tool is shown only to users who may use it.
"""

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class Suggestion:
    text: str
    # The tool the answer needs; the suggestion is hidden without it.
    needs: str | None = None


@dataclass(frozen=True)
class Page:
    key: str
    title: str
    # Route patterns as the web and mobile routers name them.
    web_route: str
    entity_types: tuple[str, ...] = ()
    starters: tuple[Suggestion, ...] = ()
    follow_ups: tuple[Suggestion, ...] = ()
    frontend_tools: tuple[str, ...] = ("open_record",)
    mobile_route: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


S = Suggestion

GENERAL_FOLLOW_UPS = (
    S("Compare with the week before", needs="analytics_summary"),
    S("Show me the conversations behind this", needs="search_interactions"),
    S("What should I look at next?"),
)

PAGES: dict[str, Page] = {
    page.key: page
    for page in (
        Page(
            key="home",
            title="Home",
            web_route="/app",
            mobile_route="/(app)/(tabs)/home",
            starters=(
                S("How are we doing today?", needs="analytics_summary"),
                S("What changed most since yesterday?", needs="analytics_summary"),
                S("What can you help me with?"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="reports",
            title="Reports",
            web_route="/app/reports",
            mobile_route="/(app)/reports",
            entity_types=("voice_agent",),
            starters=(
                S("What changed most vs last week?", needs="analytics_summary"),
                S(
                    "Why are conversations being escalated?",
                    needs="analytics_escalation_reasons",
                ),
                S("Which AI agent needs attention?", needs="analytics_by_agent"),
            ),
            follow_ups=(
                S("Break that down by day", needs="analytics_series"),
                S(
                    "Show me last week's voice escalations",
                    needs="analytics_escalation_reasons",
                ),
                S("Show me the conversations behind this", needs="search_interactions"),
            ),
            frontend_tools=("open_record", "apply_report_filters"),
        ),
        Page(
            key="conversations",
            title="Conversations",
            web_route="/app/interactions",
            mobile_route="/(app)/(tabs)/conversations",
            entity_types=("interaction",),
            starters=(
                S(
                    "Which conversations today were escalated?",
                    needs="search_interactions",
                ),
                S("Find abandoned calls from yesterday", needs="search_interactions"),
                S(
                    "What were customers calling about this week?",
                    needs="analytics_escalation_reasons",
                ),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
            frontend_tools=("open_record", "open_filtered_conversations"),
        ),
        Page(
            key="replay",
            title="Conversation",
            web_route="/app/interactions/[id]",
            mobile_route="/(app)/conversations/[id]",
            entity_types=("interaction", "customer"),
            starters=(
                S("What happened on this call?", needs="get_interaction_summary"),
                S(
                    "Summarise this call and what the agent could have done better",
                    needs="get_transcript",
                ),
                S("How was this conversation graded?", needs="get_quality_evaluation"),
            ),
            follow_ups=(
                S("What did the customer want?", needs="get_interaction_summary"),
                S("Which tools did the AI agent use?", needs="list_interaction_tools"),
                S(
                    "Find other conversations with this customer",
                    needs="search_interactions",
                ),
            ),
        ),
        Page(
            key="customers",
            title="Customers",
            web_route="/app/customers",
            mobile_route="/(app)/(tabs)/customers",
            entity_types=("customer",),
            starters=(
                S("Find conversations with a customer", needs="search_interactions"),
                S("What can you help me with?"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="customer",
            title="Customer",
            web_route="/app/customers/[id]",
            mobile_route="/(app)/customers/[id]",
            entity_types=("customer",),
            starters=(
                S(
                    "What has this customer contacted us about?",
                    needs="search_interactions",
                ),
                S("When did they last get in touch?", needs="search_interactions"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="floor",
            title="Supervisor floor",
            web_route="/app/supervisor",
            mobile_route="/(app)/(tabs)/floor",
            entity_types=("interaction", "queue", "agent"),
            starters=(
                S("How is today going so far?", needs="analytics_summary"),
                S("Who is on my team today?", needs="team_roster"),
                S(
                    "Why are conversations being escalated today?",
                    needs="analytics_escalation_reasons",
                ),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="agents",
            title="Agents",
            web_route="/app/supervisor/agents",
            entity_types=("agent", "team"),
            starters=(
                S("Who is on each team?", needs="list_teams"),
                S("Which agents speak French?", needs="team_roster"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="agent",
            title="Agent",
            web_route="/app/supervisor/agents/[id]",
            mobile_route="/(app)/floor/agents/[id]",
            entity_types=("agent",),
            starters=(
                S("How has this agent spent today?", needs="agent_activity_today"),
                S("What team and queues are they in?", needs="agent_profile"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="queues",
            title="Queues",
            web_route="/app/supervisor/queues",
            entity_types=("queue",),
            starters=(
                S("Which queues overflow, and where to?", needs="list_queues"),
                S("What skills does each queue need?", needs="queue_config"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="queue",
            title="Queue",
            web_route="/app/supervisor/queues/[id]",
            mobile_route="/(app)/floor/queues/[id]",
            entity_types=("queue",),
            starters=(
                S("How is this queue set up?", needs="queue_config"),
                S("Who has the skills this queue needs?", needs="list_skills"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="campaigns",
            title="Campaigns",
            web_route="/app/designer/campaigns",
            entity_types=("campaign",),
            starters=(S("What can you help me with?"),),
        ),
        Page(
            key="campaign",
            title="Campaign",
            web_route="/app/designer/campaigns/[id]",
            mobile_route="/(app)/campaigns/[id]",
            entity_types=("campaign",),
            starters=(
                S("Summarise this campaign's set-up"),
                S("Pause this campaign"),
            ),
        ),
        Page(
            key="voice_agents",
            title="AI agents",
            web_route="/app/designer/voice-agents",
            entity_types=("voice_agent",),
            starters=(
                S("Which AI agent escalates the most?", needs="analytics_by_agent"),
                S("How are our AI agents doing this week?", needs="analytics_by_agent"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="voice_agent",
            title="AI agent",
            web_route="/app/designer/voice-agents/[id]",
            entity_types=("voice_agent",),
            starters=(
                S(
                    "Did the latest version do better than the last one?",
                    needs="analytics_by_version",
                ),
                S(
                    "Which of this agent's tools are failing?",
                    needs="analytics_tool_errors",
                ),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="workflow",
            title="Workflow",
            web_route="/app/designer/workflows/[id]",
            entity_types=("workflow",),
            starters=(
                S(
                    "What's stopping this workflow from being published?",
                    needs="get_workflow",
                ),
                S("Walk me through this workflow", needs="get_workflow"),
            ),
        ),
        Page(
            key="billing",
            title="Billing",
            web_route="/app/settings/billing",
            mobile_route="/(app)/(tabs)/billing",
            starters=(S("What can you help me with?"),),
        ),
        Page(
            key="team",
            title="Team",
            web_route="/app/settings/team",
            mobile_route="/(app)/(tabs)/team",
            entity_types=("team", "agent"),
            starters=(
                S("What teams do we have?", needs="list_teams"),
                S("Who leads each team?", needs="list_teams"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="workspace",
            title="My desk",
            web_route="/app/workspace",
            mobile_route="/(app)/(tabs)/desk",
            entity_types=("interaction",),
            starters=(
                S(
                    "How many conversations have I handled today?",
                    needs="search_interactions",
                ),
                S(
                    "How long have I been available today?",
                    needs="agent_activity_today",
                ),
                S("Who is on my team?", needs="team_roster"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
        Page(
            key="ask",
            title="Ask Kora",
            web_route="/app/ask",
            mobile_route="/(app)/(tabs)/ask",
            starters=(
                S("How are we doing this week?", needs="analytics_summary"),
                S(
                    "Which conversations were escalated today?",
                    needs="search_interactions",
                ),
                S("What can you help me with?"),
            ),
            follow_ups=GENERAL_FOLLOW_UPS,
        ),
    )
}


def page(key: str | None) -> Page | None:
    return PAGES.get(key or "")


def suggestions(key: str | None, permitted: set[str]) -> dict[str, Any]:
    """The page's starters and follow-ups this user can ask (three each)."""

    found = page(key) or PAGES["ask"]

    def allowed(items: tuple[Suggestion, ...]) -> list[str]:
        return [s.text for s in items if s.needs is None or s.needs in permitted][:3]

    return {
        "page": found.key,
        "starters": allowed(found.starters),
        "follow_ups": allowed(found.follow_ups),
    }


def registry_json() -> dict[str, Any]:
    """The registry as the clients read it (``assistant-pages.json``)."""

    from apps.assistant.context.navigation import navigation_json

    return {
        "version": 1,
        **navigation_json(),
        "pages": [
            {
                key: value
                for key, value in asdict(item).items()
                if key not in {"starters", "follow_ups", "extra"}
            }
            for item in PAGES.values()
        ],
    }
