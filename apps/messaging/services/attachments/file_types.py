"""What a file really is, whatever its label says.

Storage links often call every file ``application/octet-stream``, and phones
sometimes call a PNG a JPEG. A voice note or photo is then lost, or refused.
"""


def real_type(content: bytes, label: str) -> str:
    """The type its first bytes show, else the label."""

    label = label.split(";")[0].strip().lower()
    if label.startswith("audio/"):
        return label

    return _from_bytes(content[:16]) or label


def _from_bytes(start: bytes) -> str:
    kind = start[8:12]

    if start.startswith(b"RIFF"):
        return {b"WEBP": "image/webp", b"WAVE": "audio/wav"}.get(kind, "")
    if start[4:8] == b"ftyp" and kind in (b"M4A ", b"M4B "):
        return "audio/mp4"

    for opening, name in (
        (b"\xff\xd8\xff", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"%PDF-", "application/pdf"),
        (b"OggS", "audio/ogg"),
        (b"ID3", "audio/mpeg"),
    ):
        if start.startswith(opening):
            return name

    return ""
