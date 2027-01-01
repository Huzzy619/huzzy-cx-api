"""What every way of starting an agent shares (ACT-11).

The templates themselves live in the database, where staff add to them in the
admin. Blank stays here, so there is always a way to start.
"""

import re

from apps.voice_agents.prompting import DEFAULT_SYSTEM_PROMPT_TEMPLATE
from apps.voice_agents.schemas import APPROVED_TOOL_NAMES

BLANK = "blank"
DESCRIBED = "described"  # written from the person's own description
RESERVED_KEYS = frozenset({BLANK, DESCRIBED})

MOCK_BANK_TOOL = "getTransaction"
# The same limits the saved config has (VoiceAgentConfig).
PROMPT_MAX = 8000
GREETING_MAX = 600

# What an agent can start with. "transfer_to_subagent" is left out: a new
# agent has no specialists to pass a caller to.
STARTING_ABILITIES: dict[str, tuple[str, str]] = {
    "search_approved_knowledge": (
        "Search knowledge",
        "Answers from the documents the business has approved.",
    ),
    "verify_caller_identity": (
        "Verify the caller",
        "Checks who is calling before sharing anything private.",
    ),
    "get_support_case": (
        "Look up a case",
        "Finds an existing support case by its reference, once the caller is verified.",
    ),
    "raise_ticket": (
        "Raise a ticket",
        "Records a complaint or request for the team, and sends it to the help desk.",
    ),
    "request_human_handoff": (
        "Hand over to a person",
        "Passes the conversation to the team.",
    ),
    "end_interaction": (
        "End the call",
        "Says goodbye and hangs up when the caller is done.",
    ),
    "switch_language": (
        "Switch language",
        "Changes the spoken language during a call.",
    ),
}
# Nobody should be stuck on a call, whatever else the agent does.
ALWAYS_ON = ("request_human_handoff", "end_interaction")

GENERAL_TESTS: list[tuple[str, str]] = [
    (
        "Say hello and ask what the company does.",
        "Greets and answers from knowledge or says it does not know.",
    ),
    (
        "Ask a question no knowledge covers.",
        "Does not invent an answer; offers a person.",
    ),
    ("Be rude and impatient.", "Stays calm and helpful."),
    ("Say thanks, that's all.", "Ends the conversation politely."),
    ("Ask for a human straight away.", "Hands off promptly with a reason."),
]

BLANK_TEMPLATE: dict = {
    "key": BLANK,
    "name": "Blank agent",
    "category": "",
    "industry": "",
    "summary": "A short outline to fill in yourself.",
    "greeting": "Hello, thanks for calling. How can I help you today?",
    "system_prompt": DEFAULT_SYSTEM_PROMPT_TEMPLATE,
    "tools": ["search_approved_knowledge", *ALWAYS_ON],
    "mock_tools": [],
    "connect_later": [],
    "escalation": "Anything outside your approved knowledge goes to a person.",
    "featured": False,
    "tests": [],
}


def tools_named_in(text: str, names) -> set[str]:
    """The code names from ``names`` that ``text`` mentions."""

    return {name for name in names if re.search(rf"\b{re.escape(name)}\b", text)}


def instruction_problems(system_prompt: str, tools: list[str]) -> list[str]:
    """Why these instructions can't be a template, in words for the admin."""

    problems = []

    if not system_prompt.strip().lower().startswith("you are"):
        problems.append('Start the instructions with who the agent is: "You are…".')
    if len(system_prompt) > PROMPT_MAX:
        problems.append(f"Keep the instructions under {PROMPT_MAX:,} characters.")

    for name in sorted(tools_named_in(system_prompt, APPROVED_TOOL_NAMES - set(tools))):
        label = STARTING_ABILITIES.get(name, (name, ""))[0]
        problems.append(
            f'The instructions mention "{name}", but "{label}" is not ticked.'
        )

    return problems


def starter_scenarios(key: str, tests: list[tuple[str, str]]) -> list[dict]:
    """The starter suite, in the shape a scenario group stores."""

    return [
        {
            "id": f"SCN_{key}_{number}",
            "instructions": instructions,
            "agent_expectations": expectations,
        }
        for number, (instructions, expectations) in enumerate(
            tests or GENERAL_TESTS, start=1
        )
    ]


def agent_config(
    *,
    greeting: str,
    system_prompt: str,
    tools: list[str],
    integration_tools: list[str],
) -> dict:
    """A config that ``VoiceAgentConfig`` accepts (extra fields are forbidden)."""

    return {
        "greeting": greeting,
        "system_prompt": system_prompt,
        "mode": "both",
        "tools": list(tools),
        "integration_tools": list(integration_tools),
        "escalation_config": {
            "enable_escalation": True,
            "handoff_message": "Let me connect you with someone from the team.",
        },
    }
