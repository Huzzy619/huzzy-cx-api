"""Never hand reserved test addresses to a real email provider.

Cypress, seeds and usability runs create users on reserved domains (RFC 2606 and
RFC 6761: ``example.com``, ``*.test``, ``*.invalid`` …). Those mailboxes do not
exist, so sending to them only spends provider quota, counts as bounces against the
sending domain and, at volume, gets the API key rate-limited. Real providers drop
these recipients; the console sender keeps them.

Controlled by ``EMAIL_SUPPRESS_RESERVED_DOMAINS`` (on by default).
"""

from django.conf import settings

RESERVED_DOMAINS = frozenset({"example.com", "example.net", "example.org"})
RESERVED_TLDS = frozenset({"test", "example", "invalid", "localhost"})

SUPPRESSED_MESSAGE_ID = "suppressed:reserved-domain"


def suppression_enabled() -> bool:
    return bool(getattr(settings, "EMAIL_SUPPRESS_RESERVED_DOMAINS", True))


def is_reserved_address(address: str) -> bool:
    """Whether this is an example or test address, which no real person has."""

    domain = (address or "").rsplit("@", 1)[-1].strip().rstrip(".").lower()
    if not domain or "@" not in (address or ""):
        return False

    if domain in RESERVED_DOMAINS or any(
        domain.endswith(f".{d}") for d in RESERVED_DOMAINS
    ):
        return True

    return domain.rsplit(".", 1)[-1] in RESERVED_TLDS


def deliverable(recipients: list[str]) -> tuple[list[str], list[str]]:
    """Split recipients into (deliverable, suppressed).

    Nothing is suppressed when the guard is off.
    """

    if not suppression_enabled():
        return list(recipients), []

    keep = [r for r in recipients if not is_reserved_address(r)]
    dropped = [r for r in recipients if is_reserved_address(r)]

    return keep, dropped
