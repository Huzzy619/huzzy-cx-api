"""Secrets that must hold before serving production traffic."""

from django.core.exceptions import ImproperlyConfigured

_MIN_LENGTH = 32
# Real random secrets use many characters; "aaaa…" does not.
_MIN_DIFFERENT_CHARACTERS = 10
# Wording used by the defaults and examples in our own repositories.
_PUBLISHED = ("change-me", "change_me", "changeme", "replace-with", "replace_me")


def require_strong_secret(name: str, value: str) -> None:
    """Refuse a secret that is missing, short, or readable in our code."""

    text = (value or "").strip()
    lowered = text.lower()
    published = lowered.startswith(("dev-", "insecure")) or any(
        marker in lowered for marker in _PUBLISHED
    )
    if (
        published
        or len(text) < _MIN_LENGTH
        or len(set(text)) < _MIN_DIFFERENT_CHARACTERS
    ):
        raise ImproperlyConfigured(
            f"{name} must be a random value of at least {_MIN_LENGTH} characters, "
            "not a development default or an example."
        )
