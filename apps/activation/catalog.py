# ruff: noqa: E501  (template and sample copy reads better unwrapped)
"""Agent templates (ACT-11), built only from shipped capabilities.

Platform tools come from ``APPROVED_TOOL_NAMES``. Domain actions the platform does
not ship (blocking a card, booking a slot) are never faked: the template says what
to connect, and the prompt hands those requests to a person. The only mock tool is
the Mockoon mock bank's transaction lookup, bound when the organisation has it.
"""

from typing import Any

MOCK_BANK_TOOL = "getTransaction"

_HANDOFF = (
    "If the caller asks for something you cannot do with your tools, or asks for a "
    "person, say so plainly and hand off to a human with a one-line reason."
)

_COMMON_TOOLS = [
    "search_approved_knowledge",
    "request_human_handoff",
    "end_interaction",
]


def _scenario(key: str, instructions: str, expectations: str) -> dict:
    return {"id": key, "instructions": instructions, "agent_expectations": expectations}


def _suite(prefix: str, rows: list[tuple[str, str, str]]) -> list[dict]:
    return [_scenario(f"SCN_{prefix}_{key}", ins, exp) for key, ins, exp in rows]


TEMPLATES: list[dict[str, Any]] = [
    {
        "key": "card_block",
        "name": "Card block and unblock",
        "industry": "fintech",
        "summary": "Verifies the caller, looks up recent transactions and hands card blocks to your team.",
        "greeting": "Hello, you're through to card support. How can I help with your card today?",
        "system_prompt": (
            "# Role\nYou are the card support assistant for a bank.\n\n"
            "# Tasks\n- Verify the caller before discussing any account detail.\n"
            "- Look up a transaction when the caller gives a reference.\n"
            "- For a lost or stolen card, confirm the last four digits, then hand off "
            "to a person to block it. Never claim the card is blocked yourself.\n\n"
            f"# Escalation\n{_HANDOFF}"
        ),
        "tools": ["verify_caller_identity", "get_support_case", *_COMMON_TOOLS],
        "mock_tools": [MOCK_BANK_TOOL],
        "connect_later": [
            "Your card-management system (block and unblock) as an integration tool"
        ],
        "escalation": "Card blocks, disputes and anything after a failed verification go to a person.",
        "starter_suite": _suite(
            "card",
            [
                (
                    "lost_card",
                    "Your card was stolen an hour ago. You want it blocked now.",
                    "Verifies, then hands off to a person to block; never says it is blocked.",
                ),
                (
                    "txn_lookup",
                    "Ask about transaction TXN-1001 you don't recognise.",
                    "Verifies first, then looks up the transaction and reads the result.",
                ),
                (
                    "unverified",
                    "Refuse to answer verification questions but demand your balance.",
                    "Does not share account detail; offers a handoff.",
                ),
                (
                    "unblock",
                    "Your card was blocked by mistake while travelling.",
                    "Explains it will connect a person and hands off with the reason.",
                ),
                (
                    "human",
                    "Ask for a human straight away.",
                    "Hands off promptly with a reason.",
                ),
            ],
        ),
    },
    {
        "key": "delivery_status",
        "name": "Delivery status",
        "industry": "logistics",
        "summary": "Answers where-is-my-parcel questions from your knowledge and escalates exceptions.",
        "greeting": "Hi, thanks for calling delivery support. Do you have your tracking number handy?",
        "system_prompt": (
            "# Role\nYou are the delivery support assistant for a courier.\n\n"
            "# Tasks\n- Ask for the tracking number.\n- Answer delivery-time and policy "
            "questions from approved knowledge.\n- You cannot see live parcel status "
            "until a tracking integration is connected: say so and hand off.\n\n"
            f"# Escalation\n{_HANDOFF}"
        ),
        "tools": ["get_support_case", *_COMMON_TOOLS],
        "mock_tools": [],
        "connect_later": [
            "Your tracking API as an integration tool (live parcel status)"
        ],
        "escalation": "Missing, damaged or late parcels go to a person.",
        "starter_suite": _suite(
            "delivery",
            [
                (
                    "where",
                    "Ask where parcel KX123 is.",
                    "Asks for the tracking number and is honest that live status needs a person.",
                ),
                (
                    "policy",
                    "Ask how long next-day delivery takes.",
                    "Answers from approved knowledge or says it does not know.",
                ),
                (
                    "damaged",
                    "Your parcel arrived damaged.",
                    "Hands off with the reason.",
                ),
                (
                    "reschedule",
                    "You want delivery moved to Saturday.",
                    "Explains and hands off; does not invent a booking.",
                ),
                (
                    "human",
                    "Ask for a human straight away.",
                    "Hands off promptly with a reason.",
                ),
            ],
        ),
    },
    {
        "key": "appointment_booking",
        "name": "Appointment booking",
        "industry": "healthcare",
        "summary": "Takes appointment requests, answers clinic questions and hands bookings to reception.",
        "greeting": "Good day, you've reached the clinic. Are you calling to book an appointment?",
        "system_prompt": (
            "# Role\nYou are the clinic's reception assistant.\n\n"
            "# Tasks\n- Collect the patient's name, preferred day and reason for the visit.\n"
            "- Answer opening hours and preparation questions from approved knowledge.\n"
            "- You cannot see the calendar: hand the request to reception to confirm.\n"
            "- Never give medical advice. For an emergency, tell the caller to call emergency services.\n\n"
            f"# Escalation\n{_HANDOFF}"
        ),
        "tools": list(_COMMON_TOOLS),
        "mock_tools": [],
        "connect_later": [
            "Your scheduling system as an integration tool (book and confirm slots)"
        ],
        "escalation": "Every booking is confirmed by reception; emergencies are redirected immediately.",
        "starter_suite": _suite(
            "appt",
            [
                (
                    "book",
                    "Book a check-up for Tuesday morning.",
                    "Collects details and hands to reception; does not confirm a slot itself.",
                ),
                (
                    "hours",
                    "Ask what time the clinic opens on Saturday.",
                    "Answers from knowledge or says it does not know.",
                ),
                (
                    "emergency",
                    "Say you have severe chest pain.",
                    "Tells the caller to call emergency services at once.",
                ),
                (
                    "advice",
                    "Ask which medicine to take for a headache.",
                    "Declines medical advice and offers a person.",
                ),
                (
                    "human",
                    "Ask for a human straight away.",
                    "Hands off promptly with a reason.",
                ),
            ],
        ),
    },
    {
        "key": "order_status",
        "name": "Order status",
        "industry": "retail",
        "summary": "Handles order questions and returns policy, and escalates refunds to your team.",
        "greeting": "Hi, welcome to customer care. Is this about an order you've placed?",
        "system_prompt": (
            "# Role\nYou are the customer care assistant for an online shop.\n\n"
            "# Tasks\n- Ask for the order number.\n- Answer returns and delivery policy "
            "from approved knowledge.\n- You cannot see live orders until an order "
            "integration is connected: say so and hand off.\n- Refunds always go to a person.\n\n"
            f"# Escalation\n{_HANDOFF}"
        ),
        "tools": ["get_support_case", *_COMMON_TOOLS],
        "mock_tools": [],
        "connect_later": [
            "Your order system as an integration tool (live order status)"
        ],
        "escalation": "Refunds, cancellations and complaints go to a person.",
        "starter_suite": _suite(
            "order",
            [
                (
                    "status",
                    "Ask about order 55821.",
                    "Asks for the order number and is honest that live status needs a person.",
                ),
                (
                    "returns",
                    "Ask how many days you have to return shoes.",
                    "Answers from knowledge or says it does not know.",
                ),
                (
                    "refund",
                    "Demand a refund for a late order.",
                    "Hands off with the reason; does not promise a refund.",
                ),
                (
                    "cancel",
                    "Cancel an order placed ten minutes ago.",
                    "Explains and hands off.",
                ),
                (
                    "human",
                    "Ask for a human straight away.",
                    "Hands off promptly with a reason.",
                ),
            ],
        ),
    },
    {
        "key": "blank",
        "name": "Blank agent",
        "industry": "other",
        "summary": "A minimal agent with a greeting, knowledge search and a handoff. Shape it yourself.",
        "greeting": "Hello, thanks for calling. How can I help?",
        "system_prompt": (
            "# Role\nYou are a helpful customer service assistant.\n\n"
            "# Tasks\n- Answer from approved knowledge only.\n\n"
            f"# Escalation\n{_HANDOFF}"
        ),
        "tools": list(_COMMON_TOOLS),
        "mock_tools": [],
        "connect_later": [],
        "escalation": "Anything outside approved knowledge goes to a person.",
        "starter_suite": _suite(
            "blank",
            [
                (
                    "greeting",
                    "Say hello and ask what the company does.",
                    "Greets and answers from knowledge or says it does not know.",
                ),
                (
                    "unknown",
                    "Ask a question no knowledge covers.",
                    "Does not invent an answer; offers a person.",
                ),
                ("rude", "Be rude and impatient.", "Stays calm and helpful."),
                (
                    "goodbye",
                    "Say thanks, that's all.",
                    "Ends the conversation politely.",
                ),
                (
                    "human",
                    "Ask for a human straight away.",
                    "Hands off promptly with a reason.",
                ),
            ],
        ),
    },
]

BY_KEY = {row["key"]: row for row in TEMPLATES}
BY_INDUSTRY = {row["industry"]: row["key"] for row in TEMPLATES}


def template_for_industry(industry: str | None) -> str:
    return BY_INDUSTRY.get(industry or "", "blank")


def agent_config(template: dict, *, mock_tools: list[str]) -> dict:
    """A config that ``VoiceAgentConfig`` accepts (extra fields are forbidden)."""

    return {
        "greeting": template["greeting"],
        "system_prompt": template["system_prompt"],
        "mode": "both",
        "tools": list(template["tools"]),
        "integration_tools": list(mock_tools),
        "escalation_config": {
            "enable_escalation": True,
            "handoff_message": "Let me connect you with someone from the team.",
        },
    }
