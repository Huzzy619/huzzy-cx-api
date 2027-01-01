#!/usr/bin/env python3
"""A tiny local registrar between Linphone and LiveKit SIP, both directions.

Linphone 6 will not place a call until registration succeeds, and LiveKit SIP
does not accept REGISTER. This process:

- listens on 127.0.0.1:5062 for Linphone, answers REGISTER with 200 OK, and
  forwards Linphone's calls to LiveKit SIP on 127.0.0.1:5060;
- listens on port 5070 for LiveKit's outbound calls (the outbound trunk points
  at host.docker.internal:5070) and relays them to the registered Linphone
  over the TCP connection Linphone already holds open, so Linphone needs no
  fixed SIP port.

Messages are routed by Call-ID: anything in a dialog LiveKit started goes back
to LiveKit's connection, everything else goes to LiveKit SIP on 5060.

Stop it with Ctrl-C. Linphone must use this proxy:

    reg_proxy=<sip:127.0.0.1:5062;transport=tcp>
    reg_sendregister=1

KORA_REGISTRAR_OUTBOUND_HOST sets the address the 5070 listener binds to
(default 0.0.0.0, because containers reach the Mac through OrbStack's or Docker
Desktop's host gateway, not the Mac's loopback).
"""

import logging
import os
import re
import secrets
import socket
import threading

LISTEN = ("127.0.0.1", 5062)
UPSTREAM = ("127.0.0.1", 5060)
OUTBOUND_LISTEN = (os.environ.get("KORA_REGISTRAR_OUTBOUND_HOST", "0.0.0.0"), 5070)
# How LiveKit SIP, inside its container, reaches the 5070 listener.
ADVERTISE = os.environ.get("KORA_REGISTRAR_ADVERTISE", "host.docker.internal:5070")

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


class Link:
    """One TCP connection, with a lock so several threads can write to it."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.lock = threading.Lock()

    def send(self, data: bytes) -> None:
        with self.lock:
            self.sock.sendall(data)


_state_lock = threading.Lock()
_linphone: Link | None = None  # the last Linphone connection that registered
_dialogs: dict[str, Link] = {}  # Call-ID -> LiveKit connection that started it


def call_id(raw: bytes) -> str:
    head = raw.split(b"\r\n\r\n", 1)[0].decode("utf-8", "replace")
    match = re.search(r"(?im)^(?:call-id|i)\s*:\s*(\S+)", head)
    return match.group(1) if match else ""


def first_line(raw: bytes) -> str:
    return raw.split(b"\r\n", 1)[0].decode("utf-8", "replace")[:200]


_CONTACT = re.compile(r"(?im)^((?:contact|m)\s*:[^<\r\n]*<sip:(?:[^@>;]+@)?)([^>]+)")


def via_registrar(raw: bytes) -> bytes:
    """Point Linphone's Contact at the 5070 listener.

    Linphone advertises a loopback contact (127.0.0.1:<its TCP port>). From
    inside LiveKit's container that address is the container itself, so the
    ACK, re-INVITE or BYE LiveKit sends to it never arrive. With the contact
    rewritten, those requests come back through this registrar instead.
    """

    head, sep, body = raw.partition(b"\r\n\r\n")
    text = _CONTACT.sub(
        lambda m: m.group(1) + ADVERTISE + ";transport=tcp",
        head.decode("utf-8", "replace"),
    )
    return text.encode() + sep + body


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
    global _linphone
    log.info("linphone connected from %s", peer)
    client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    me = Link(client)
    client_lock = me.lock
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

            upstream.sendall(via_registrar(strip_our_route(message)))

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
                with _state_lock:
                    _linphone = me

                me.send(ok_register(message))
                log.info("answered REGISTER with 200")
                continue

            with _state_lock:
                livekit = _dialogs.get(call_id(message))

            if livekit is not None:
                # Part of a call LiveKit placed: answer on LiveKit's connection.
                livekit.send(via_registrar(strip_our_route(message)))
                continue

            forward(message)
    except OSError as exc:
        log.info("linphone connection closed: %s", exc)
    finally:
        stop.set()

        with _state_lock:
            if _linphone is me:
                _linphone = None

        client.close()

        if upstream is not None:
            upstream.close()


def unavailable(raw: bytes) -> bytes:
    """480 for a LiveKit INVITE when no Linphone has registered."""

    head = raw.split(b"\r\n\r\n", 1)[0].decode("utf-8", "replace")
    keep = {"via", "v", "from", "f", "to", "t", "call-id", "i", "cseq"}
    out = ["SIP/2.0 480 Temporarily Unavailable"]
    for line in head.split("\r\n")[1:]:
        if ":" in line and line.split(":", 1)[0].strip().lower() in keep:
            out.append(line)

    out.append("Content-Length: 0")
    return ("\r\n".join(out) + "\r\n\r\n").encode()


def handle_livekit(sock: socket.socket, peer: tuple) -> None:
    """Relay a LiveKit-initiated connection (outbound calls) to Linphone."""

    log.info("livekit connected from %s", peer)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    me = Link(sock)
    mine: set[str] = set()
    buf = bytearray()

    try:
        while True:
            message = read_message(sock, buf)
            if message is None:
                break

            log.info("livekit (outbound) -> %s", first_line(message))
            cid = call_id(message)

            with _state_lock:
                linphone = _linphone
                if cid:
                    _dialogs[cid] = me
                    mine.add(cid)

            if linphone is None:
                if first_line(message).upper().startswith("INVITE"):
                    me.send(unavailable(message))
                    log.info("no Linphone registered; answered 480")
                continue

            try:
                linphone.send(message)
            except OSError as exc:
                log.info("could not reach Linphone: %s", exc)
    except OSError as exc:
        log.info("livekit (outbound) connection closed: %s", exc)
    finally:
        with _state_lock:
            for cid in mine:
                if _dialogs.get(cid) is me:
                    del _dialogs[cid]
        sock.close()


def listen(address: tuple, handler) -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(address)
    server.listen(8)

    while True:
        conn, peer = server.accept()
        threading.Thread(target=handler, args=(conn, peer), daemon=True).start()


def serve() -> None:
    threading.Thread(
        target=listen, args=(OUTBOUND_LISTEN, handle_livekit), daemon=True
    ).start()
    log.info("listening on %s:%s, forwarding calls to %s:%s", *LISTEN, *UPSTREAM)
    log.info("listening on %s:%s for LiveKit outbound calls", *OUTBOUND_LISTEN)
    listen(LISTEN, handle_client)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    serve()
