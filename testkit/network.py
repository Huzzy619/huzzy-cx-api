"""Refuse connections that leave this machine while tests run.

Loopback stays open for the test containers. This covers Python sockets only;
clients written in native code are kept away by the blank test settings.
"""

import ipaddress
import socket

_NETWORK = {socket.AF_INET, socket.AF_INET6}


def _is_local(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


def _guard(original):
    def connect(sock, address):
        if sock.family in _NETWORK and not _is_local(str(address[0])):
            raise OSError(f"network access is blocked in tests: {address}")
        return original(sock, address)

    return connect


socket.socket.connect = _guard(socket.socket.connect)
socket.socket.connect_ex = _guard(socket.socket.connect_ex)
