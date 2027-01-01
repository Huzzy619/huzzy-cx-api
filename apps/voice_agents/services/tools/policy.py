"""Which published tools are available before the caller is verified."""

from apps.voice_agents.schemas import VERIFICATION_REQUIRED_TOOLS


def split_tool_allowlist(
    allowlist: list[str], verified_only: set[str] | frozenset[str] = frozenset()
) -> tuple[list[str], list[str]]:
    """Return the unverified list and the full verified list.

    Order follows the published allowlist. Protected lookups, and the
    integration tools in ``verified_only`` (see ``integration_verified_only``),
    stay off the unverified list, so the model is not offered a tool it would
    be refused. The proxy still re-checks identity on every call.
    """

    hidden = VERIFICATION_REQUIRED_TOOLS | set(verified_only)
    verified = [str(name) for name in allowlist]
    unverified = [name for name in verified if name not in hidden]

    return unverified, verified
