"""Section slug → payload builder."""

from __future__ import annotations

from collections.abc import Callable

from backoffice.cache import cache_key, remember_json
from backoffice.metrics.sections import (
    billing,
    campaigns,
    integrations,
    interactions,
    telephony,
    voice_ai,
    workforce,
)

from .catalog import SECTIONS, SectionMeta

SectionBuilder = Callable[[int], dict]

BUILDERS: dict[str, SectionBuilder] = {
    "interactions": interactions.build,
    "voice-ai": voice_ai.build,
    "telephony": telephony.build,
    "campaigns": campaigns.build,
    "billing": billing.build,
    "integrations": integrations.build,
    "workforce": workforce.build,
}

assert set(BUILDERS) == {section.slug for section in SECTIONS}


def section_payload(section: SectionMeta, days: int, *, force: bool = False) -> dict:
    builder = BUILDERS[section.slug]
    return remember_json(
        cache_key("section", section.slug, days),
        lambda: builder(days),
        force=force,
    )
