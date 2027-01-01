"""What a published agent must look like before a stranger may talk to it.

Checked when a call starts, not only at set-up: anyone who can edit the demo
workspace could publish a version that hands over or records. The platform
refuses every tool that is not in the published list, so an agent that passes
here cannot reach staff, send a message or change anything.
"""

from typing import Any

SAFE_TOOLS = {"search_approved_knowledge", "end_interaction"}
# The voices visitors choose from belong to this speech provider.
VOICE_PROVIDER = "cartesia"


def demo_problems(config: dict[str, Any]) -> list[str]:
    """Why visitors may not talk to this version. Empty when they may."""

    problems = []

    if config.get("mode", "voice") == "text":
        problems.append("It must answer by voice.")

    extra = sorted(set(config.get("tools") or []) - SAFE_TOOLS)
    if extra or config.get("integration_tools") or config.get("sub_agents"):
        named = f" ({', '.join(extra)})" if extra else ""
        problems.append(
            "Only knowledge search and ending the call may be switched on" + named + "."
        )

    if _section(config, "escalation_config").get("enable_escalation"):
        problems.append("Handing over to a person must be off.")

    if (
        config.get("recording_required")
        or config.get("simulation_recording")
        or config.get("read_recording_disclosure")
    ):
        problems.append("Recording must be off.")

    if _section(_section(config, "pipeline"), "tts").get("provider") != VOICE_PROVIDER:
        problems.append("It must use the standard voices, which visitors choose from.")

    return problems


def _section(config: dict[str, Any], key: str) -> dict[str, Any]:
    value = config.get(key)
    return value if isinstance(value, dict) else {}
