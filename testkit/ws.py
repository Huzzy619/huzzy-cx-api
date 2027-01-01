"""WebSocket test helpers: connect and authenticate the way the console does."""

from channels.testing import WebsocketCommunicator


async def open_socket(
    application, path: str, token: str, *, timeout: float = 15
) -> WebsocketCommunicator:
    """Connect, send the first-frame ``auth``, and consume ``auth.ok``.

    The next frame on the returned communicator is the consumer's hello.
    """

    socket = WebsocketCommunicator(application, path)
    connected, _ = await socket.connect(timeout=timeout)
    assert connected is True
    await socket.send_json_to({"type": "auth", "token": token})
    ok = await socket.receive_json_from(timeout=timeout)
    assert ok["type"] == "auth.ok", ok

    return socket


__all__ = ["open_socket"]
