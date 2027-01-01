"""What a worker may use is decided by its credentials and transport."""

import pytest

from voice_worker.config.capabilities import (
    ConfigurationError,
    check_startup,
    describe,
    resolve_capabilities,
)
from voice_worker.config.settings import WorkerSettings

_PROVIDER_KEYS = {
    "openai_api_key": "sk-openai-test",
    "deepgram_api_key": "dg-test",
    "cartesia_api_key": "ca-test",
}


def _settings(**overrides) -> WorkerSettings:
    values = {
        "livekit_url": "ws://livekit:7880",
        "livekit_api_key": "devkey",
        "livekit_api_secret": "dev-secret",
        "voice_pipeline_mode": "plugins",
        "livekit_inference_api_key": "",
        "livekit_inference_api_secret": "",
        "openai_api_key": "",
        "anthropic_api_key": "",
        "deepgram_api_key": "",
        "cartesia_api_key": "",
        "custom_endpoints": "{}",
        "custom_speech_endpoints": "{}",
        "custom_llm_base_url": "",
        "custom_llm_model": "",
    }

    values.update(overrides)
    return WorkerSettings(_env_file=None, **values)


@pytest.mark.parametrize("raw", ["inferrence", "cloud", "none"])
def test_invalid_mode_raises(raw):
    with pytest.raises(ValueError, match="VOICE_PIPELINE_MODE"):
        _settings(voice_pipeline_mode=raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("", "plugins"), ("BYO", "plugins"), ("lk_inference", "inference")],
)
def test_documented_mode_aliases_still_work(raw, expected):
    assert _settings(voice_pipeline_mode=raw).voice_pipeline_mode == expected


def test_devkey_only_selects_v1_mini_and_vad():
    caps = resolve_capabilities(_settings())
    assert caps.inference_credentials is False
    assert caps.cloud_transport is False
    assert caps.turn_detector_version == "v1-mini"
    assert caps.interruption_mode == "vad"


def test_cloud_creds_select_adaptive():
    caps = resolve_capabilities(
        _settings(
            livekit_inference_api_key="APIxxx",
            livekit_inference_api_secret="secret",
        )
    )

    assert caps.inference_credentials is True
    assert caps.cloud_transport is False
    assert caps.turn_detector_version == "v1"
    assert caps.interruption_mode == "adaptive"


def test_half_an_inference_pair_is_not_a_credential():
    caps = resolve_capabilities(_settings(livekit_inference_api_key="APIxxx"))
    assert caps.inference_credentials is False


@pytest.mark.parametrize(
    ("url", "is_cloud"),
    [
        ("wss://project.livekit.cloud", True),
        ("wss://project.livekit.cloud:443/path", True),
        ("wss://livekit.cloud.example.com", False),
        ("ws://notlivekit.cloud", False),
        ("ws://127.0.0.1:7880", False),
    ],
)
def test_cloud_transport_comes_only_from_the_host(url, is_cloud):
    caps = resolve_capabilities(_settings(livekit_url=url))
    assert caps.cloud_transport is is_cloud
    assert caps.inference_credentials is is_cloud


def test_inference_without_cloud_creds_raises():
    settings = _settings(voice_pipeline_mode="inference", **_PROVIDER_KEYS)

    with pytest.raises(ConfigurationError) as error:
        check_startup(settings)

    assert "LIVEKIT_INFERENCE_API_KEY" in str(error.value)
    assert "LIVEKIT_INFERENCE_API_SECRET" in str(error.value)


def test_inference_with_creds_needs_no_provider_keys():
    check_startup(
        _settings(
            voice_pipeline_mode="inference",
            livekit_inference_api_key="APIxxx",
            livekit_inference_api_secret="secret",
        )
    )


@pytest.mark.parametrize(
    ("missing", "variable"),
    [
        ("openai_api_key", "OPENAI_API_KEY"),
        ("deepgram_api_key", "DEEPGRAM_API_KEY"),
        ("cartesia_api_key", "CARTESIA_API_KEY"),
    ],
)
def test_plugins_mode_names_each_missing_default_key(missing, variable):
    keys = {**_PROVIDER_KEYS, missing: ""}
    with pytest.raises(ConfigurationError, match=variable):
        check_startup(_settings(**keys))


def test_plugins_mode_with_all_default_keys_starts():
    check_startup(_settings(**_PROVIDER_KEYS))


def test_startup_summary_states_choices_without_secrets():
    settings = _settings(
        livekit_inference_api_key="APIsecretkey",
        livekit_inference_api_secret="very-secret",
        **_PROVIDER_KEYS,
    )

    line = describe(settings)
    assert "mode=plugins" in line
    assert "turn_detector=v1" in line
    assert "interruption=adaptive" in line
    assert "noise_cancellation=unavailable" in line

    for secret in ("APIsecretkey", "very-secret", "sk-openai-test", "dg-test"):
        assert secret not in line


@pytest.mark.parametrize(
    "raw",
    ["{not json", "[]", '{"a": "text"}', '{"a": {"kind": "llm"}}'],
)
def test_bad_custom_endpoint_configuration_fails_startup(raw):
    with pytest.raises(ConfigurationError, match="CUSTOM_ENDPOINTS"):
        check_startup(_settings(custom_endpoints=raw, **_PROVIDER_KEYS))


def test_custom_domain_in_front_of_cloud_needs_the_explicit_flag():
    guessed = resolve_capabilities(_settings(livekit_url="wss://rtc.example.com"))
    assert guessed.cloud_transport is False
    flagged = resolve_capabilities(
        _settings(livekit_url="wss://rtc.example.com", livekit_is_cloud=True)
    )
    assert flagged.cloud_transport is True
    assert flagged.inference_credentials is True


def test_flag_can_mark_a_cloud_host_as_self_hosted():
    caps = resolve_capabilities(
        _settings(livekit_url="wss://p.livekit.cloud", livekit_is_cloud=False)
    )
    assert caps.cloud_transport is False
