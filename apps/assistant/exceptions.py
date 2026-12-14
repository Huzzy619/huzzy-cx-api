"""Ask Kora's domain errors (each maps to one HTTP status)."""

from apps.common.exceptions import KoraError


class ThreadBusyError(KoraError):
    """A run is already answering in this thread."""

    code = "assistant_thread_busy"
    http_status = 409
