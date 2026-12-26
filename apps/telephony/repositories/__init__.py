"""Telephony persistence helpers. Provider adapters live under providers/."""

from apps.telephony.repositories.direct_call import (
    direct_call_repository,
    outbound_number_repository,
)

__all__ = ["direct_call_repository", "outbound_number_repository"]
