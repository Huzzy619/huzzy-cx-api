"""The worker refuses to register when it could not serve a call."""

import logging

import pytest

from voice_worker.config.settings import reset_settings
from voice_worker.jobs import agent_server


@pytest.fixture
def run_app_calls(monkeypatch):
    calls: list = []
    monkeypatch.setattr(agent_server.cli, "run_app", calls.append)

    for name in ("DEEPGRAM_API_KEY", "CARTESIA_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(name, "key-for-test")

    monkeypatch.setenv("VOICE_PIPELINE_MODE", "plugins")
    monkeypatch.setenv("CUSTOM_ENDPOINTS", "{}")
    monkeypatch.setenv("CUSTOM_SPEECH_ENDPOINTS", "{}")
    reset_settings()
    yield calls
    reset_settings()


def test_bad_configuration_stops_before_registering(run_app_calls, monkeypatch):
    monkeypatch.setenv("DEEPGRAM_API_KEY", "")
    reset_settings()

    with pytest.raises(SystemExit) as stopped:
        agent_server.main(["start"])

    assert "DEEPGRAM_API_KEY" in str(stopped.value)
    assert run_app_calls == []


def test_good_configuration_logs_build_and_choices(run_app_calls, caplog, monkeypatch):
    monkeypatch.setenv("GIT_SHA", "abc1234")

    with caplog.at_level(logging.INFO, logger="voice_worker.jobs.agent_server"):
        agent_server.main(["start"])

    assert run_app_calls == [agent_server.server]
    assert "git=abc1234" in caplog.text
    assert "source=" in caplog.text
    assert "mode=plugins" in caplog.text


def test_download_files_does_not_need_credentials(run_app_calls, monkeypatch):
    monkeypatch.setenv("DEEPGRAM_API_KEY", "")
    reset_settings()
    agent_server.main(["download-files"])
    assert run_app_calls == [agent_server.server]


def test_source_fingerprint_is_stable_and_content_based(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    first = agent_server.source_fingerprint(tmp_path)
    assert first == agent_server.source_fingerprint(tmp_path)
    (tmp_path / "a.py").write_text("x = 2\n")
    assert agent_server.source_fingerprint(tmp_path) != first


_INFERENCE_VARS = (
    "LIVEKIT_INFERENCE_URL",
    "LIVEKIT_INFERENCE_API_KEY",
    "LIVEKIT_INFERENCE_API_SECRET",
)


def test_blank_inference_variables_do_not_hide_the_cloud_keys(
    run_app_calls, monkeypatch
):
    # Compose passes unset variables as "", which the SDK would use as the key.
    import os

    for name in _INFERENCE_VARS:
        monkeypatch.setenv(name, "")

    reset_settings()
    agent_server.main(["start"])
    assert not any(name in os.environ for name in _INFERENCE_VARS)


def test_inference_pair_from_dotenv_reaches_the_sdk(run_app_calls, monkeypatch):
    import os

    from voice_worker.config.settings import WorkerSettings

    for name in _INFERENCE_VARS:
        monkeypatch.delenv(name, raising=False)

    from_file = WorkerSettings(
        livekit_inference_api_key="APIfile",
        livekit_inference_api_secret="file-secret",
    )
    monkeypatch.setattr(agent_server, "get_settings", lambda: from_file)

    try:
        agent_server.main(["start"])
        assert os.environ["LIVEKIT_INFERENCE_API_KEY"] == "APIfile"
        assert os.environ["LIVEKIT_INFERENCE_API_SECRET"] == "file-secret"
        assert "LIVEKIT_INFERENCE_URL" not in os.environ
    finally:
        for name in _INFERENCE_VARS:
            os.environ.pop(name, None)
