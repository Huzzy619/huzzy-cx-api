"""Agent ``language`` is now a code speech providers accept as-is.

``en-NG`` was the default, but Deepgram, Cartesia and OpenAI have no such
code (Deepgram refuses the stream with HTTP 400). Agents keep their Nigerian
English prompt guidance through the new prompt-only ``locale`` field.
"""

from django.db import migrations

OLD = "en-NG"
NEW = "en"
OPEN_SESSION_STATUSES = ("initializing", "active")


def _to_provider_codes(apps, schema_editor):
    version_model = apps.get_model("voice_agents", "VoiceAgentVersion")
    for version in version_model.objects.filter(config__language=OLD).iterator():
        config = dict(version.config)
        config["language"] = NEW
        config.setdefault("locale", OLD)
        version.config = config
        version.save(update_fields=["config"])

    # Calls still running would otherwise pass the old code to the worker.
    session_model = apps.get_model("voice_agents", "VoiceSession")
    session_model.objects.filter(
        language=OLD, status__in=OPEN_SESSION_STATUSES
    ).update(language=NEW)


def _to_locale_codes(apps, schema_editor):
    version_model = apps.get_model("voice_agents", "VoiceAgentVersion")
    for version in version_model.objects.filter(
        config__language=NEW, config__locale=OLD
    ).iterator():
        config = dict(version.config)
        config["language"] = OLD
        config.pop("locale", None)
        version.config = config
        version.save(update_fields=["config"])


class Migration(migrations.Migration):
    dependencies = [
        ("voice_agents", "0011_alter_voicesession_language"),
    ]

    operations = [migrations.RunPython(_to_provider_codes, _to_locale_codes)]
