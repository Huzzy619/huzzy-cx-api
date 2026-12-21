"""The voices a person can pick for Ask Kora voice mode (AK22).

Ids are the speech provider's voice ids. The app never sends one: it sends our
slug, and the server maps it, so only voices in this list can ever be used.
Names and descriptions are ours; the provider is never named in the UI.
"""

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

# Which stored clip belongs to which voice or intro line. Written by
# `manage.py generate_voice_samples` when it uploads the clips.
MANIFEST = Path(__file__).parent / "manifest.json"
SAMPLE_TEXT = "Hi, I'm Kora. This is how I sound. Ask me anything about your day."
DEFAULT_SLUG = "jacqueline"

# Spoken in the default voice during the first-time welcome (AK22).
INTROS = {
    "welcome": (
        "Hi, I'm Kora. I'm about to go live, so you can simply talk to me, "
        "and I'll get things done as we go. Here's what to expect."
    ),
    "choose": (
        "Great. Now pick the voice you'd like me to have. "
        "Swipe through them and you'll hear a taste of each."
    ),
}


@dataclass(frozen=True)
class Voice:
    slug: str
    name: str
    character: str
    provider_id: str


VOICES: tuple[Voice, ...] = (
    Voice(
        "jacqueline",
        "Jacqueline",
        "Calm and reassuring",
        "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc",
    ),
    Voice(
        "skylar",
        "Skylar",
        "Friendly and upbeat",
        "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4",
    ),
    Voice(
        "daniel", "Daniel", "Clear and modern", "47c38ca4-5f35-497b-b1a3-415245fb35e1"
    ),
    Voice(
        "gemma", "Gemma", "Confident, British", "62ae83ad-4f6a-430b-af41-a9bede9286ca"
    ),
    Voice(
        "archie",
        "Archie",
        "Warm and chatty, British",
        "ef191366-f52f-447a-a398-ed8c0f2943a1",
    ),
    Voice(
        "julia", "Julia", "Soft and unhurried", "273f9ef7-9fc2-4def-88bb-ab108c6249ca"
    ),
    Voice(
        "lindiwe",
        "Lindiwe",
        "Composed and professional",
        "8d673f7e-4a22-47fd-973a-ead9a85b7187",
    ),
    Voice(
        "arlo", "Arlo", "Easygoing, Australian", "12e85709-099c-480a-ba3e-875c41a9611a"
    ),
)

_BY_SLUG = {voice.slug: voice for voice in VOICES}


@cache
def _manifest() -> dict[str, dict[str, str]]:
    if not MANIFEST.exists():
        return {"voices": {}, "intros": {}}
    return json.loads(MANIFEST.read_text())


def sample_key(slug: str) -> str | None:
    """Where the sample of one voice is stored, or None if not uploaded yet."""

    return _manifest()["voices"].get(slug)


def intro_key(name: str) -> str | None:
    return _manifest()["intros"].get(name)


def voice_for(slug: str | None) -> Voice:
    """The chosen voice, or the default when none is saved or it was retired."""

    return _BY_SLUG.get(slug or "", _BY_SLUG[DEFAULT_SLUG])


def is_voice(slug: str) -> bool:
    return slug in _BY_SLUG
