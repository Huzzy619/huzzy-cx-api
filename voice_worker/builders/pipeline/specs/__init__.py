"""One spec per speech/LLM provider: what it accepts and how to build it.

Each spec turns a resolved selection into the keyword arguments its LiveKit
plugin takes, and nothing else. Adding a provider means one spec here, an
entry in ``registry.py`` and a row in ``provider_catalog``.
"""

from voice_worker.builders.pipeline.specs.registry import (
    llm_spec,
    stt_spec,
    tts_spec,
)

__all__ = ["llm_spec", "stt_spec", "tts_spec"]
