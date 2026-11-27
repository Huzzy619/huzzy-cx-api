"""Configuration that must hold before serving production traffic."""

from django.core.exceptions import ImproperlyConfigured

_DEVELOPMENT_TOKEN = "dev-voice-worker-token"
_MIN_LENGTH = 32


def require_strong_worker_token(token: str) -> None:
    """The shared token can start a session for any tenant's number."""

    if token == _DEVELOPMENT_TOKEN or len(token or "") < _MIN_LENGTH:
        raise ImproperlyConfigured(
            "VOICE_WORKER_TOKEN must be a random value of at least "
            f"{_MIN_LENGTH} characters, not the development default."
        )
