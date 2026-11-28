"""Redis hosts for the Channels layer.

channels_redis blocks on BZPOPMIN for up to 5s per receive. redis-py 8
defaults socket_timeout to 5s too, so an idle consumer's read could time out
first and crash the WebSocket with "Timeout reading from redis". The socket
timeout must comfortably exceed the blocking wait; connects stay bounded so a
dead Redis still fails fast.
"""

SOCKET_TIMEOUT_SECONDS = 30
CONNECT_TIMEOUT_SECONDS = 5


def channel_layer_hosts(redis_url: str) -> list[dict]:
    return [
        {
            "address": redis_url,
            "socket_timeout": SOCKET_TIMEOUT_SECONDS,
            "socket_connect_timeout": CONNECT_TIMEOUT_SECONDS,
            "health_check_interval": 15,
        }
    ]
