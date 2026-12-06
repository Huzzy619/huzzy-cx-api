"""Move agents off models the provider catalog no longer offers.

The catalog lists only models that work: retired ones (Cartesia Sonic 2) and
ones being retired (OpenAI's GPT-4o and GPT-4.1 family) are gone, so a stored
config naming one would fail validation. Each moves to its successor, in the
pipeline selection and in the legacy mirror strings alike.

Not reversible: the old models are leaving their providers.
"""

from django.db import migrations

# (layer, provider) -> {removed model: replacement}
REPLACEMENTS: dict[tuple[str, str], dict[str, str]] = {
    ("llm", "openai"): {
        "gpt-4o-mini": "gpt-6-sol",
        "gpt-4o": "gpt-6-sol",
        "gpt-4.1-mini": "gpt-6-sol",
        "gpt-4.1": "gpt-6-sol",
    },
    ("llm", "anthropic"): {
        "claude-sonnet-4-6": "claude-sonnet-5-5",
        "claude-haiku-4-5": "claude-haiku-5-5",
    },
    ("tts", "cartesia"): {"sonic-2": "sonic-3.6"},
    ("tts", "openai"): {"gpt-4o-tts": "gpt-4o-mini-tts"},
}

# Bare legacy LLM ids (no provider) were read as OpenAI.
BARE_LLM_PROVIDER = "openai"


def _replace(layer: str, provider: str | None, model: str | None) -> str | None:
    if not provider or not model:
        return None
    return REPLACEMENTS.get((layer, provider), {}).get(model)


def _replace_legacy(layer: str, value: str | None) -> str | None:
    """``provider/model`` (or a bare LLM id) with the model replaced."""
    if not value:
        return None
    provider, slash, model = value.partition("/")
    if not slash:
        if layer != "llm":
            return None
        new = _replace(layer, BARE_LLM_PROVIDER, value)
        return f"{BARE_LLM_PROVIDER}/{new}" if new else None
    model = model.split(":", 1)[0]  # Inference strings may carry ":language"
    new = _replace(layer, provider.lower(), model)
    return f"{provider}/{new}" if new else None


def updated_config(config: dict) -> dict | None:
    """The config with removed models replaced, or None when none were used."""
    changed = False
    config = dict(config)

    pipeline = config.get("pipeline")
    if isinstance(pipeline, dict):
        pipeline = dict(pipeline)
        for layer in ("llm", "stt", "tts"):
            selection = pipeline.get(layer)
            if not isinstance(selection, dict):
                continue
            new = _replace(layer, selection.get("provider"), selection.get("model"))
            if new:
                pipeline[layer] = {**selection, "model": new}
                changed = True
        config["pipeline"] = pipeline

    new_model = _replace_legacy("llm", config.get("model"))
    if new_model:
        config["model"] = new_model
        changed = True

    transcription = config.get("transcription_config")
    if isinstance(transcription, dict):
        transcription = dict(transcription)
        for layer, key in (("stt", "stt_model"), ("tts", "tts_model")):
            new = _replace_legacy(layer, transcription.get(key))
            if new:
                transcription[key] = new
                changed = True
        config["transcription_config"] = transcription

    return config if changed else None


def _use_current_models(apps, schema_editor):
    version_model = apps.get_model("voice_agents", "VoiceAgentVersion")
    for version in version_model.objects.iterator():
        config = updated_config(version.config or {})
        if config is not None:
            version.config = config
            version.save(update_fields=["config"])


class Migration(migrations.Migration):
    dependencies = [
        ("voice_agents", "0012_language_provider_codes"),
    ]

    operations = [migrations.RunPython(_use_current_models, migrations.RunPython.noop)]
