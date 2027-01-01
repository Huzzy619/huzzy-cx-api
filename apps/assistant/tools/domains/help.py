"""Product help (AK09): how to do things in Kora CX.

The articles are a short built-in index of where things live and how they
work. When the product docs site has content, this tool should search it
instead (come-back-to: help index).
"""

import re

from pydantic import BaseModel, Field

from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import ToolContext

ARTICLES: tuple[dict[str, str], ...] = (
    {
        "title": "Top up credits",
        "path": "/app/settings/billing",
        "body": (
            "Settings → Billing shows the credit balance, credit use and "
            "invoices. Owners and finance can top up credits there; payment "
            "opens a checkout page. Credits arrive once payment confirms."
        ),
    },
    {
        "title": "Invite a teammate and set their role",
        "path": "/app/settings/team",
        "body": (
            "Settings → Team: invite people by email and pick a role (owner, "
            "admin, supervisor, agent, QA, finance). The role decides what "
            "they can see and change."
        ),
    },
    {
        "title": "Create and run an outbound campaign",
        "path": "/app/designer/campaigns",
        "body": (
            "Designer → Campaigns: create a campaign, pick its AI agent and "
            "phone line, import the audience list, then send it for approval. "
            "Once approved it can be started, paused and resumed."
        ),
    },
    {
        "title": "Change an AI agent's prompt and publish it",
        "path": "/app/designer/voice-agents",
        "body": (
            "Designer → Voice agents opens Agent Studio. Edit the draft, run "
            "the test suite, then publish. Publishing needs the tests to pass "
            "or an acknowledgement. Ask Kora can draft a change but never "
            "publishes."
        ),
    },
    {
        "title": "Test an AI agent with scenarios",
        "path": "/app/designer/voice-agents",
        "body": (
            "In Agent Studio, the Tests tab lists scenarios. Make one from a "
            "real conversation with 'Create test from this call', then run "
            "the suite against the draft."
        ),
    },
    {
        "title": "Set up queues and routing",
        "path": "/app/supervisor/queues",
        "body": (
            "Supervisor → Queues lists queues, who is in each and their "
            "settings (maximum wait, routing). Admins change settings; "
            "supervisors can move agents between queues."
        ),
    },
    {
        "title": "Approve refunds and other high-risk actions",
        "path": "/app/supervisor/approvals",
        "body": (
            "Supervisor → Approvals lists requests waiting for a decision. "
            "Approving may ask for your password or a phone confirmation."
        ),
    },
    {
        "title": "Review conversations and quality",
        "path": "/app/interactions",
        "body": (
            "Interactions lists every call and chat with filters. Open one "
            "for the transcript, summary, recording and quality score. QA "
            "Studio is under Supervisor."
        ),
    },
    {
        "title": "Reports and daily insights",
        "path": "/app/reports",
        "body": (
            "Reports shows volume, AI resolution, escalations, handle time "
            "and quality over any period. Answers saved from Ask Kora appear "
            "there and refresh when opened."
        ),
    },
    {
        "title": "Connect a phone number or messaging channel",
        "path": "/app/settings/telephony",
        "body": (
            "Settings → Telephony connects phone numbers; Settings → "
            "Messaging connects WhatsApp and SMS senders."
        ),
    },
    {
        "title": "API keys and webhooks",
        "path": "/app/developer",
        "body": (
            "Developer → API keys creates keys for the REST API; Developer → "
            "Webhooks sends events to your own endpoints."
        ),
    },
    {
        "title": "Notifications and alerts",
        "path": "/app/notifications",
        "body": (
            "Notifications lists your alerts. Choose email, push or SMS for "
            "each kind in your profile."
        ),
    },
    {
        "title": "Turn on two-step sign-in",
        "path": "/app/settings/security",
        "body": (
            "Settings → Security: require two-step sign-in for the "
            "organisation and see sign-in activity."
        ),
    },
)


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]+", text.lower()) if len(word) > 2}


class HelpArgs(BaseModel):
    query: str = Field(min_length=2, max_length=200, description="What the user asked.")


@assistant_tool(
    name="search_help",
    domain="help",
    label="Checking the help",
    description=(
        "How to do something in Kora CX and where it is: short help articles "
        "with the page to open."
    ),
    permission=None,
    args_model=HelpArgs,
    examples=(
        "How do I invite a teammate?",
        "Where do I top up credits?",
        "How do I publish an AI agent?",
    ),
)
async def search_help(ctx: ToolContext, args: HelpArgs) -> dict:
    asked = _words(args.query)
    scored = []
    for article in ARTICLES:
        title, body = _words(article["title"]), _words(article["body"])
        score = 2 * len(asked & title) + len(asked & body)
        if score:
            scored.append((score, article))

    scored.sort(key=lambda pair: -pair[0])
    return {"items": [article for _, article in scored[:3]]}
