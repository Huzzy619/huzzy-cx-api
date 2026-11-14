"""Which published tools are available before the caller is verified."""

from __future__ import annotations

from apps.voice_agents.schemas import VERIFICATION_REQUIRED_TOOLS


def split_tool_allowlist(allowlist: list[str]) -> tuple[list[str], list[str]]:
    """Return the unverified list and the full verified list.

    Order follows the published allowlist. Protected lookups stay off the
    unverified list. The proxy still re-checks identity on every call.
    """

    verified = [str(name) for name in allowlist]
    unverified = [name for name in verified if name not in VERIFICATION_REQUIRED_TOOLS]
    return unverified, verified
