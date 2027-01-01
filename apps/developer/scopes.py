"""Scopes that may be granted to public API keys.

API key scopes are the same colon-style strings the permission matrix uses, so a
route guarded by ``request.auth.require(Permission.X)`` is automatically scoped
for key principals. Only the strings below can be issued to a key; anything
else (for example ``developer:keys:manage`` or ``workflows:publish``) is
rejected at creation time, so a key can never manage keys or reach control-plane
and internal routes.
"""

from dataclasses import dataclass

from apps.common.exceptions import ValidationError
from apps.common.permissions import Permission


@dataclass(frozen=True)
class PublicScope:
    name: str
    group: str
    description: str


PUBLIC_SCOPES: tuple[PublicScope, ...] = (
    PublicScope(
        Permission.INTERACTIONS_READ,
        "interactions",
        "List and read interactions.",
    ),
    PublicScope(
        Permission.INTERACTIONS_RECORD,
        "interactions",
        "Read recordings and transcripts.",
    ),
    PublicScope(
        Permission.CAMPAIGNS_READ, "campaigns", "List and read outbound campaigns."
    ),
    PublicScope(
        Permission.CAMPAIGNS_RUN,
        "campaigns",
        "Start, pause, resume and finish approved campaigns.",
    ),
    PublicScope(
        Permission.CALLBACKS_READ, "callbacks", "List callbacks and voice channels."
    ),
    PublicScope(Permission.CALLBACKS_CREATE, "callbacks", "Create callback requests."),
    PublicScope(
        Permission.VOICE_AGENTS_READ,
        "voice_agents",
        "List voice agents, without their instructions.",
    ),
    PublicScope(
        Permission.WEBHOOKS_MANAGE,
        "webhooks",
        "Add, change and delete webhook endpoints, and read their signing secrets.",
    ),
)

PUBLIC_SCOPE_NAMES: frozenset[str] = frozenset(s.name for s in PUBLIC_SCOPES)


def scopes_as_dicts() -> list[dict[str, str]]:
    return [
        {"name": s.name, "group": s.group, "description": s.description}
        for s in PUBLIC_SCOPES
    ]


def validate_scopes(scopes: list[str]) -> list[str]:
    """Return de-duplicated scopes, or raise when empty or outside the catalog."""

    cleaned = list(dict.fromkeys(s.strip() for s in scopes if s and s.strip()))
    if not cleaned:
        raise ValidationError("Select at least one scope.")

    unknown = sorted(set(cleaned) - PUBLIC_SCOPE_NAMES)
    if unknown:
        raise ValidationError(
            "Unsupported scopes: " + ", ".join(unknown),
            unsupported=unknown,
        )

    return cleaned
