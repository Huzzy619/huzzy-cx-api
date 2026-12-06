"""The suite must not place calls or spend provider credit."""

import os
import socket

import pytest

from voice_worker.config.settings import WorkerSettings


def test_a_dotenv_file_is_not_read(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-real\n")
    monkeypatch.chdir(tmp_path)
    assert WorkerSettings().openai_api_key == ""


def test_no_real_credentials_are_visible():
    settings = WorkerSettings()
    assert settings.livekit_url.endswith(".invalid")
    assert settings.kora_api_base_url.startswith("http://kora.invalid")
    assert not settings.voice_worker_token
    assert not any(
        os.environ.get(name)
        for name in ("LIVEKIT_API_SECRET", "DEEPGRAM_API_KEY", "CARTESIA_API_KEY")
    )


@pytest.mark.parametrize("host", ["127.0.0.1", "203.0.113.1"])
def test_network_connections_are_refused(host):
    # Loopback too: a running local API or LiveKit server can start real calls.
    with socket.socket() as sock, pytest.raises(OSError, match="blocked in tests"):
        sock.connect((host, 7880))
