"""Voice activity detection for every session and transcript job.

The SDK's bundled Silero VAD (``inference.VAD``) loads its model once, before
any job, and shares it across job processes. The ``silero`` plugin would import
onnxruntime and build a fresh ONNX session on the event loop of each call
(about a second, cold), so it is not used.
"""

from livekit.agents import inference, vad

# The silero plugin's default, kept so turn-taking does not change.
# ``inference.VAD`` would default to 0.25 s.
MIN_SILENCE_DURATION = 0.55


def build_vad() -> vad.VAD:
    return inference.VAD(model="silero", min_silence_duration=MIN_SILENCE_DURATION)
