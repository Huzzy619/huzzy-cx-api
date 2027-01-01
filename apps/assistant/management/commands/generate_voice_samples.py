"""Render each voice's sample and the welcome lines once, upload them to the
voice bucket, and write the manifest that says which key is which.

    CARTESIA_API_KEY=... python manage.py generate_voice_samples

Keys carry a hash of the audio, so a changed clip is a new key and old
caches never serve it. Commit `voices/manifest.json`; run again only when a
voice is added or a line changes.
"""

import hashlib
import json
import os

import httpx
from django.core.management.base import BaseCommand, CommandError

from apps.assistant.voices.catalogue import (
    INTROS,
    MANIFEST,
    SAMPLE_TEXT,
    VOICES,
    voice_for,
)
from apps.assistant.voices.storage import PREFIX, put_clip


def _render(key: str, text: str, voice_id: str) -> bytes:
    reply = httpx.post(
        "https://api.cartesia.ai/tts/bytes",
        headers={"Authorization": f"Bearer {key}", "Cartesia-Version": "2025-04-16"},
        json={
            "model_id": "sonic-3",
            "transcript": text,
            "voice": {"mode": "id", "id": voice_id},
            "language": "en",
            "output_format": {
                "container": "mp3",
                "sample_rate": 44100,
                "bit_rate": 96000,
            },
        },
        timeout=60,
    )

    reply.raise_for_status()
    return reply.content


def _store(name: str, audio: bytes) -> str:
    key = f"{PREFIX}{name}-{hashlib.sha256(audio).hexdigest()[:10]}.mp3"
    put_clip(key, audio)
    return key


class Command(BaseCommand):
    help = "Render, upload and list the Ask Kora voice clips."

    def handle(self, *args, **options):
        speech_key = os.environ.get("CARTESIA_API_KEY")
        if not speech_key:
            raise CommandError("Set CARTESIA_API_KEY.")

        manifest: dict[str, dict[str, str]] = {"voices": {}, "intros": {}}
        for voice in VOICES:
            audio = _render(speech_key, SAMPLE_TEXT, voice.provider_id)
            manifest["voices"][voice.slug] = _store(voice.slug, audio)
            self.stdout.write(f"{voice.slug}: {manifest['voices'][voice.slug]}")

        default = voice_for(None).provider_id
        for name, text in INTROS.items():
            audio = _render(speech_key, text, default)
            manifest["intros"][name] = _store(f"intro-{name}", audio)
            self.stdout.write(f"intro {name}: {manifest['intros'][name]}")

        MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n")
        self.stdout.write(f"Wrote {MANIFEST}")
