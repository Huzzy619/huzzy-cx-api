import pytest

from apps.messaging.services.attachments.file_types import real_type

pytestmark = pytest.mark.unit

UNKNOWN = "application/octet-stream"


@pytest.mark.parametrize(
    ("content", "label", "expected"),
    [
        (b"\x00\x00\x00\x1cftypM4A \x00\x00", UNKNOWN, "audio/mp4"),
        (b"OggS\x00\x02", UNKNOWN, "audio/ogg"),
        (b"ID3\x04", "", "audio/mpeg"),
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", UNKNOWN, "audio/wav"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", UNKNOWN, "image/webp"),
        (b"\x89PNG\r\n\x1a\n", "image/jpeg", "image/png"),
        (b"anything", "audio/ogg; codecs=opus", "audio/ogg"),
        (b"\x00\x00\x00\x1cftypmp42", "video/mp4", "video/mp4"),
        (b"", UNKNOWN, UNKNOWN),
    ],
)
def test_the_contents_win_over_a_vague_label(content, label, expected):
    assert real_type(content, label) == expected
