"""Keep the suite off real services.

Only a worker started by hand may place calls or spend provider credit. Tests
see no ``.env``, no exported credentials and no network. The LiveKit media
client is native code the socket guard cannot see, so the URLs are unusable too.
"""

import os
import socket

from voice_worker.config.settings import WorkerSettings

WorkerSettings.model_config["env_file"] = None

_SETTING_NAMES = {name.upper() for name in WorkerSettings.model_fields}
for _name in list(os.environ):
    if _name.upper() in _SETTING_NAMES or _name.upper().startswith("LIVEKIT_"):
        del os.environ[_name]
os.environ["LIVEKIT_URL"] = "ws://livekit.invalid"
os.environ["KORA_API_BASE_URL"] = "http://kora.invalid/api/v1"

_NETWORK = {socket.AF_INET, socket.AF_INET6}


def _guard(original):
    def connect(sock, address):
        # Loopback is refused too: a local API or LiveKit server starts calls.
        if sock.family in _NETWORK:
            raise OSError(f"network access is blocked in tests: {address}")
        return original(sock, address)

    return connect


socket.socket.connect = _guard(socket.socket.connect)
socket.socket.connect_ex = _guard(socket.socket.connect_ex)
