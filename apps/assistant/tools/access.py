"""What a user can and can't ask about, in words, from their permitted tools.

The prompt carries it so the model can say "you don't have access to
conversations" instead of guessing (ASK-UX-40), and ``list_my_access``
returns it when the user asks.
"""

from apps.assistant.tools.registry import Permitted
from apps.assistant.tools.spec import Scope

# Each domain in the user's words, in the order Kora lists them.
DOMAIN_NAMES = {
    "analytics": "contact-centre figures (escalation, resolution, handle time)",
    "interactions": "past conversations, their summaries and quality scores",
    "transcripts": "transcripts",
    "workforce": "teams and agents",
    "routing": "queues and skills",
}
# Data Ask Kora has no tools to read yet, for anyone.
NOT_YET = "live floor and queue status, campaigns, AI agent set-up, billing"


def _domain(name: str, tool: str) -> str:
    return "transcripts" if tool == "get_transcript" else name


def access(permitted: dict[str, Permitted]) -> dict[str, list[str]]:
    """Domains this user sees fully, sees for their own records only, or
    can't see."""

    scopes: dict[str, Scope] = {}
    for name, item in permitted.items():
        domain = _domain(item.spec.domain, name)
        if domain not in DOMAIN_NAMES:
            continue
        # A domain counts as organisation-wide if any of its tools is.
        if scopes.get(domain) != Scope.ORGANISATION:
            scopes[domain] = item.scope
    full = [
        DOMAIN_NAMES[d] for d in DOMAIN_NAMES if scopes.get(d) == Scope.ORGANISATION
    ]
    own = [DOMAIN_NAMES[d] for d in DOMAIN_NAMES if scopes.get(d) == Scope.OWN]
    hidden = [DOMAIN_NAMES[d] for d in DOMAIN_NAMES if d not in scopes]
    return {"can_see": full, "own_only": own, "cannot_see": hidden}


def access_note(permitted: dict[str, Permitted]) -> str:
    """The prompt's "You can see / cannot see" paragraph."""

    seen = access(permitted)
    lines = []
    if seen["can_see"]:
        lines.append("The user can see: " + "; ".join(seen["can_see"]) + ".")
    if seen["own_only"]:
        lines.append(
            "For their own records only (conversations they handled, their own "
            "team): " + "; ".join(seen["own_only"]) + ". Say so when you answer "
            'with these, e.g. "I can see your own stats only."'
        )
    if seen["cannot_see"]:
        lines.append(
            "The user has no access to: " + "; ".join(seen["cannot_see"]) + ". "
            "If they ask about these, say they don't have access (\"You don't "
            "have access to conversations.\") and don't guess."
        )
    lines.append(
        f"No one can look up {NOT_YET} through Ask Kora yet. This is about "
        "reading data, not about proposing changes."
    )
    return "\n".join(lines)
