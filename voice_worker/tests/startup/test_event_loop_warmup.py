"""Nothing slow and one-time runs on a call's event loop.

LiveKit's loop monitor reported the worker stalling a call for over a second
while importing onnxruntime (pulled in by the silero plugin) and building an
ONNX session, and again while loading the CA bundle for the platform client.
"""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

from livekit.agents import inference

from voice_worker.builders.pipeline.components.vad import (
    MIN_SILENCE_DURATION,
    build_vad,
)
from voice_worker.clients.kora_client import KoraClient, shared_ssl_context
from voice_worker.config.settings import get_settings, reset_settings
from voice_worker.jobs import agent_server

WORKER_ROOT = Path(__file__).resolve().parents[2]


def test_vad_is_the_sdk_preloaded_one_with_the_old_silence_duration():
    vad = build_vad()
    assert isinstance(vad, inference.VAD)
    assert vad.min_silence_duration == MIN_SILENCE_DURATION == 0.55


def test_session_and_transcript_jobs_never_import_onnxruntime():
    # A fresh interpreter: other tests may already have imported it.
    script = """
import sys
from voice_worker.jobs import agent_server
from voice_worker.jobs.people import transcribe
from voice_worker.builders.session import SessionBuilder
from voice_worker.builders.pipeline.components.vad import build_vad
build_vad()
transcribe.default_engine()
leaked = sorted(m for m in sys.modules if m.split(".")[0] == "onnxruntime"
                or m.startswith("livekit.plugins.silero"))
assert not leaked, leaked
"""

    env = {
        **os.environ,
        "VOICE_PIPELINE_MODE": "plugins",
        "DEEPGRAM_API_KEY": "key-for-test",
        "CARTESIA_API_KEY": "key-for-test",
        "OPENAI_API_KEY": "key-for-test",
    }

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=WORKER_ROOT.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr


def test_platform_clients_share_one_tls_context(monkeypatch):
    monkeypatch.setenv("VOICE_PIPELINE_MODE", "plugins")
    reset_settings()
    seen: list = []
    monkeypatch.setattr(
        "voice_worker.clients.kora_client.httpx.AsyncClient",
        lambda **kwargs: seen.append(kwargs["verify"]) or MagicMock(),
    )

    try:
        KoraClient(get_settings())
        KoraClient(get_settings())
    finally:
        reset_settings()

    assert seen == [shared_ssl_context(), shared_ssl_context()]
    assert seen[0] is seen[1]


def test_prewarm_builds_the_tls_context_before_any_job():
    shared_ssl_context.cache_clear()
    assert agent_server.server.setup_fnc is agent_server.prewarm

    agent_server.prewarm(MagicMock())

    assert shared_ssl_context.cache_info().currsize == 1


def test_prewarm_imports_the_provider_plugins_off_the_call(monkeypatch):
    imported: list[str] = []
    monkeypatch.setattr(
        agent_server.importlib, "import_module", lambda name: imported.append(name)
    )
    agent_server.prewarm(MagicMock())
    assert imported == list(agent_server.PREWARM_PLUGINS)
    assert "livekit.plugins.anthropic" in imported
    # Silero would pull in onnxruntime, which the VAD no longer needs.
    assert not any("silero" in name for name in imported)


def test_a_missing_plugin_does_not_stop_the_worker(monkeypatch):
    def _missing(name):
        raise ImportError(name)

    monkeypatch.setattr(agent_server.importlib, "import_module", _missing)
    agent_server.prewarm(MagicMock())  # logs, does not raise
