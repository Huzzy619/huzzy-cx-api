"""Check that audio flows both ways on a local SIP call with LiveKit SIP.

Behaves like Linphone on the host: it advertises 127.0.0.1 in its SDP, sends
PCMU silence and counts the RTP packets that come back from the agent. No
packets back means a caller would hear nothing.

Call a DID (inbound to the agent):

    uv run python scripts/dev_sip_media_probe.py call +2342013370102

Register with scripts/dev_linphone_registrar.py and answer the next call
LiveKit places (outbound, e.g. a campaign test-call):

    uv run python scripts/dev_sip_media_probe.py answer --wait 60
"""

from __future__ import annotations

import argparse
import random
import re
import socket
import struct
import time
import uuid

_SDP = (
    "v=0\r\n"
    "o=probe 1 1 IN IP4 127.0.0.1\r\n"
    "s=probe\r\n"
    "c=IN IP4 127.0.0.1\r\n"
    "t=0 0\r\n"
    "m=audio {port} RTP/AVP 0 101\r\n"
    "a=rtpmap:0 PCMU/8000\r\n"
    "a=rtpmap:101 telephone-event/8000\r\n"
    "a=sendrecv\r\n"
)


def _read_message(sock: socket.socket, buf: bytearray) -> tuple[str, str]:
    while True:
        head_end = buf.find(b"\r\n\r\n")
        if head_end >= 0:
            head = buf[:head_end].decode(errors="replace")
            match = re.search(r"(?im)^(?:content-length|l):\s*(\d+)", head)
            total = head_end + 4 + (int(match.group(1)) if match else 0)
            if len(buf) >= total:
                body = buf[head_end + 4 : total].decode(errors="replace")
                del buf[:total]
                return head, body

        chunk = sock.recv(65535)
        if not chunk:
            raise ConnectionError("SIP connection closed")

        buf.extend(chunk)


def _read_response(sock: socket.socket, buf: bytearray) -> tuple[int, str, str]:
    while True:
        head, body = _read_message(sock, buf)
        if head.startswith("SIP/2.0"):
            return int(head.split()[1]), head, body


def _header(head: str, name: str) -> str:
    match = re.search(rf"(?im)^{name}:\s*(.+)$", head)
    return match.group(1).strip() if match else ""


def _headers(head: str, names: set[str]) -> list[str]:
    return [
        line
        for line in head.split("\r\n")[1:]
        if ":" in line and line.split(":", 1)[0].strip().lower() in names
    ]


def _rtp_socket() -> tuple[socket.socket, int]:
    rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rtp.bind(("0.0.0.0", 0))
    rtp.settimeout(0.02)

    return rtp, rtp.getsockname()[1]


def _sdp_value(pattern: str, sdp: str) -> str:
    match = re.search(pattern, sdp)
    if match is None:
        raise SystemExit(f"The SDP answer has nothing matching {pattern!r}:\n{sdp}")

    return match.group(1)


def _exchange_media(
    rtp: socket.socket, sdp: str, seconds: float
) -> tuple[int, int, int]:
    remote_ip = _sdp_value(r"c=IN IP4 (\S+)", sdp)
    remote_port = int(_sdp_value(r"m=audio (\d+)", sdp))
    print(
        f"Agent media at {remote_ip}:{remote_port}; "
        f"ours at 127.0.0.1:{rtp.getsockname()[1]}"
    )
    ssrc = random.getrandbits(32)
    seq, ts = random.getrandbits(16), random.getrandbits(32)
    sent = received = loud = 0
    deadline = time.monotonic() + seconds
    next_send = time.monotonic()

    while time.monotonic() < deadline:
        if time.monotonic() >= next_send:
            header = struct.pack("!BBHII", 0x80, 0, seq & 0xFFFF, ts & 0xFFFFFFFF, ssrc)
            rtp.sendto(header + b"\xff" * 160, (remote_ip, remote_port))
            seq, ts, sent = seq + 1, ts + 160, sent + 1
            next_send += 0.02

        try:
            data, _ = rtp.recvfrom(2048)
        except TimeoutError:
            continue

        if len(data) > 12 and (data[1] & 0x7F) == 0:
            received += 1
            # PCMU silence is 0xFF/0x7F; anything else is sound.
            if any(b not in (0xFF, 0x7F) for b in data[12:]):
                loud += 1

    return sent, received, loud


def _report(sent: int, received: int, loud: int) -> int:
    print(
        f"Sent {sent} packets; received {received} RTP packets from the agent, "
        f"{loud} with sound"
    )
    return 0 if loud else 1


def call(args: argparse.Namespace) -> int:
    rtp, rtp_port = _rtp_socket()
    sip = socket.create_connection((args.host, args.port), timeout=10)
    local_port = sip.getsockname()[1]
    call_id, tag = uuid.uuid4().hex, uuid.uuid4().hex[:8]
    target = f"sip:{args.did}@{args.host}:{args.port};transport=tcp"
    via = f"Via: SIP/2.0/TCP 127.0.0.1:{local_port};branch=z9hG4bK{{b}};rport"
    sdp = _SDP.format(port=rtp_port)
    sip.sendall(
        (
            f"INVITE {target} SIP/2.0\r\n{via.format(b=uuid.uuid4().hex[:10])}\r\n"
            f"From: <sip:{args.caller}@127.0.0.1>;tag={tag}\r\n"
            f"To: <sip:{args.did}@{args.host}>\r\n"
            f"Call-ID: {call_id}\r\nCSeq: 1 INVITE\r\n"
            f"Contact: <sip:{args.caller}@127.0.0.1:{local_port};transport=tcp>\r\n"
            "Max-Forwards: 70\r\nContent-Type: application/sdp\r\n"
            f"Content-Length: {len(sdp)}\r\n\r\n{sdp}"
        ).encode()
    )

    buf = bytearray()

    while True:
        status, head, body = _read_response(sip, buf)
        print(f"<- {status}")

        if status >= 200:
            break

    if status != 200:
        print(f"Call failed with {status}")
        return 2

    to = _header(head, "To")
    dialog = (
        f"From: <sip:{args.caller}@127.0.0.1>;tag={tag}\r\n"
        f"To: {to}\r\nCall-ID: {call_id}\r\n"
    )
    sip.sendall(
        (
            f"ACK {target} SIP/2.0\r\n{via.format(b=uuid.uuid4().hex[:10])}\r\n{dialog}"
            "CSeq: 1 ACK\r\nMax-Forwards: 70\r\nContent-Length: 0\r\n\r\n"
        ).encode()
    )

    result = _exchange_media(rtp, body, args.seconds)

    sip.sendall(
        (
            f"BYE {target} SIP/2.0\r\n{via.format(b=uuid.uuid4().hex[:10])}\r\n{dialog}"
            "CSeq: 2 BYE\r\nMax-Forwards: 70\r\nContent-Length: 0\r\n\r\n"
        ).encode()
    )

    return _report(*result)


def answer(args: argparse.Namespace) -> int:
    rtp, rtp_port = _rtp_socket()
    sip = socket.create_connection(("127.0.0.1", args.registrar_port), timeout=10)
    local_port = sip.getsockname()[1]
    aor = f"sip:{args.user}@127.0.0.1"
    sip.sendall(
        (
            f"REGISTER sip:127.0.0.1 SIP/2.0\r\n"
            f"Via: SIP/2.0/TCP 127.0.0.1:{local_port}"
            f";branch=z9hG4bK{uuid.uuid4().hex[:10]};rport\r\n"
            f"From: <{aor}>;tag={uuid.uuid4().hex[:8]}\r\nTo: <{aor}>\r\n"
            f"Call-ID: {uuid.uuid4().hex}\r\nCSeq: 1 REGISTER\r\n"
            f"Contact: <sip:{args.user}@127.0.0.1:{local_port};transport=tcp>\r\n"
            "Max-Forwards: 70\r\nContent-Length: 0\r\n\r\n"
        ).encode()
    )

    buf = bytearray()
    sip.settimeout(args.wait)
    status, _, _ = _read_response(sip, buf)
    print(f"Registered: {status}. Waiting up to {args.wait:.0f}s for a call")

    while True:
        head, body = _read_message(sip, buf)
        if head.startswith("INVITE"):
            break

    print(f"<- {head.splitlines()[0]}")
    dialog = _headers(
        head, {"via", "v", "from", "f", "call-id", "i", "cseq", "record-route"}
    )
    to = _header(head, "To") + f";tag={uuid.uuid4().hex[:8]}"
    contact = f"Contact: <sip:{args.user}@127.0.0.1:{local_port};transport=tcp>"
    common = "\r\n".join([*dialog, f"To: {to}", contact])
    sip.sendall(
        f"SIP/2.0 180 Ringing\r\n{common}\r\nContent-Length: 0\r\n\r\n".encode()
    )
    sdp = _SDP.format(port=rtp_port)
    sip.sendall(
        (
            f"SIP/2.0 200 OK\r\n{common}\r\nContent-Type: application/sdp\r\n"
            f"Content-Length: {len(sdp)}\r\n\r\n{sdp}"
        ).encode()
    )

    print("-> 200 OK")
    result = _exchange_media(rtp, body, args.seconds)

    return _report(*result)


def main() -> int:
    parser = argparse.ArgumentParser()
    modes = parser.add_subparsers(dest="mode", required=True)
    c = modes.add_parser("call", help="call a DID")
    c.add_argument("did")
    c.add_argument("--caller", default="+2348031234567")
    c.add_argument("--host", default="127.0.0.1")
    c.add_argument("--port", type=int, default=5060)
    c.add_argument("--seconds", type=float, default=8.0)
    a = modes.add_parser("answer", help="register and answer LiveKit's next call")
    a.add_argument("--user", default="probe")
    a.add_argument("--registrar-port", type=int, default=5062)
    a.add_argument("--wait", type=float, default=60.0)
    a.add_argument("--seconds", type=float, default=8.0)
    args = parser.parse_args()

    return call(args) if args.mode == "call" else answer(args)


if __name__ == "__main__":
    raise SystemExit(main())
