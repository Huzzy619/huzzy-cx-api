"""Application close codes (4000-4999 are reserved for applications).

The console client keys its reconnect behaviour off these, so keep them stable.
"""

from enum import IntEnum


class CloseCode(IntEnum):
    # Missing, invalid or expired token. Client refreshes, then reconnects.
    UNAUTHENTICATED = 4001
    # Authenticated, but this role may not open this socket. Do not retry.
    FORBIDDEN = 4003
    # No auth frame in time, or the client stopped sending heartbeats.
    TIMEOUT = 4008
    # Token revoked or membership lost while the socket was open.
    REVOKED = 4009
    # Client sent frames faster than the per-socket budget.
    RATE_LIMITED = 4029
