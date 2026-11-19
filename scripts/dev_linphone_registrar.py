#!/usr/bin/env python3
"""Accept Linphone REGISTER locally and forward calls to LiveKit SIP.

Linphone 6 will not place a call until registration succeeds. LiveKit SIP
does not accept REGISTER. This process listens on 127.0.0.1:5062, answers
REGISTER with 200 OK, and forwards every other SIP message to
127.0.0.1:5060.

Stop it with Ctrl-C. Linphone must use this proxy:

    reg_proxy=<sip:127.0.0.1:5062;transport=tcp>
    reg_sendregister=1
"""

import logging
import secrets
import socket
import threading

LISTEN = ("127.0.0.1", 5062)
UPSTREAM = ("127.0.0.1", 5060)

log = logging.getLogger("linphone-registrar")


def read_message(sock: socket.socket, buf: bytearray) -> bytes | None:
    while True:
        sep = buf.find(b"\r\n\r\n")
        if sep != -1:
            header = buf[:sep].decode("utf-8", "replace")
            length = 0
            for line in header.split("\r\n")[1:]:
                lowered = line.lower()
                if lowered.startswith("content-length:") or lowered.startswith("l:"):
                    try:
                        length = int(line.split(":", 1)[1].strip() or "0")
                    except ValueError:
                        length = 0
                    break
            total = sep + 4 + length
            if len(buf) >= total:
                message = bytes(buf[:total])
                del buf[:total]
                return message
        chunk = sock.recv(65535)
        if not chunk:
            return None
        buf.extend(chunk)


def ok_register(raw: bytes) -> bytes:
    head = raw.split(b"\r\n\r\n", 1)[0].decode("utf-8", "replace")
    lines = head.split("\r\n")
    out = ["SIP/2.0 200 OK"]
    saw_contact = False
    for line in lines[1:]:
        if not line or ":" not in line:
            continue
        name = line.split(":", 1)[0].strip().lower()
        if name in {"via", "v", "from", "f", "call-id", "i", "cseq"}:
            out.append(line)
        elif name in {"to", "t"}:
            if "tag=" not in line.lower():
                line += ";tag=" + secrets.token_hex(6)
            out.append(line)
        elif name in {"contact", "m"}:
            saw_contact = True
            if "expires=" not in line.lower():
                line += ";expires=3600"
            out.append(line)
    if not saw_contact:
        out.append("Contact: <sip:127.0.0.1:5062;transport=tcp>;expires=3600")
    out.append("Expires: 3600")
    out.append("Content-Length: 0")
    return ("\r\n".join(out) + "\r\n\r\n").encode()


def strip_our_route(raw: bytes) -> bytes:
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("utf-8", "replace").split("\r\n")
    kept = [lines[0]]
    for line in lines[1:]:
        name = line.split(":", 1)[0].strip().lower() if ":" in line else ""
        if name in {"route", "ro"} and "5062" in line:
            continue
        kept.append(line)
    return ("\r\n".join(kept) + "\r\n\r\n").encode() + body


def handle_client(client: socket.socket, peer: tuple) -> None:
    log.info("linphone connected from %s", peer)
    client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    client_lock = threading.Lock()
    upstream_lock = threading.Lock()
    upstream: socket.socket | None = None
    stop = threading.Event()

    def pump_upstream(link: socket.socket) -> None:
        try:
            while not stop.is_set():
                data = link.recv(65535)
                if not data:
                    break
                first = data.split(b"\r\n", 1)[0].decode("utf-8", "replace")
                log.info("livekit -> %s", first[:200])
                with client_lock:
                    client.sendall(data)
        except OSError as exc:
            log.info("livekit connection closed: %s", exc)

    def forward(message: bytes) -> None:
        nonlocal upstream
        with upstream_lock:
            if upstream is None:
                link = socket.create_connection(UPSTREAM, timeout=5)
                link.settimeout(None)
                link.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                upstream = link
                threading.Thread(
                    target=pump_upstream, args=(link,), daemon=True
                ).start()
            upstream.sendall(strip_our_route(message))

    buf = bytearray()
    try:
        while not stop.is_set():
            message = read_message(client, buf)
            if message is None:
                break
            first = message.split(b"\r\n", 1)[0].decode("utf-8", "replace")
            log.info("linphone -> %s", first[:200])
            method = first.split(" ", 1)[0].upper()
            if method == "REGISTER":
                with client_lock:
                    client.sendall(ok_register(message))
                log.info("answered REGISTER with 200")
                continue
            forward(message)
    except OSError as exc:
        log.info("linphone connection closed: %s", exc)
    finally:
        stop.set()
        client.close()
        if upstream is not None:
            upstream.close()


def serve() -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(LISTEN)
    server.listen(8)
    log.info("listening on %s:%s, forwarding calls to %s:%s", *LISTEN, *UPSTREAM)
    while True:
        client, peer = server.accept()
        threading.Thread(target=handle_client, args=(client, peer), daemon=True).start()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    serve()
