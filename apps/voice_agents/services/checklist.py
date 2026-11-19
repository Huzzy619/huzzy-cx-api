"""Publish checklist for voice agent configuration."""

from apps.voice_agents.prompting import prompt_structure_warnings


async def evaluate_publish_checklist(
    *, name: str, config: dict, organisation_id=None
) -> dict:
    required: list[dict] = []
    warnings: list[dict] = []

    def req(key: str, ok: bool, label: str) -> None:
        required.append({"key": key, "ok": ok, "label": label})

    def warn(key: str, ok: bool, label: str) -> None:
        warnings.append({"key": key, "ok": ok, "label": label})

    req("name", bool(str(name or "").strip()), "Agent name")
    req("greeting", bool(str(config.get("greeting") or "").strip()), "Greeting")
    req("model", bool(str(config.get("model") or "").strip()), "Model")
    req(
        "system_prompt",
        bool(str(config.get("system_prompt") or "").strip()),
        "System prompt",
    )
    for item in prompt_structure_warnings(config.get("system_prompt")):
        warn(item["key"], False, item["label"])
    mode = str(config.get("mode") or "voice").lower()
    warn("mode", mode in {"voice", "text", "both"}, f"Mode: {mode}")
    warn("voice", bool(str(config.get("voice") or "").strip()), "Voice")
    tools = config.get("tools") or []
    warn("tools", isinstance(tools, list) and len(tools) > 0, "Tools selected")

    speech_raw = config.get("speech_config")
    speech = speech_raw if isinstance(speech_raw, dict) else {}
    warn(
        "ambient_sound",
        True,
        f"Ambient sound: {speech.get('ambient_sound') or 'none'}",
    )

    disclosure = str(config.get("recording_disclosure") or "").strip()
    read_flag = bool(config.get("read_recording_disclosure"))
    recording_required = bool(config.get("recording_required"))
    if recording_required or disclosure or read_flag:
        req(
            "recording_disclosure",
            bool(disclosure) and read_flag,
            "Recording disclosure text + acknowledgement",
        )
    else:
        warn(
            "recording_disclosure",
            True,
            "Recording disclosure (optional unless recording is required)",
        )

    integration_tools = config.get("integration_tools") or []
    if integration_tools and organisation_id is not None:
        from apps.integrations.models import ToolDefinition

        active = {
            name
            async for name in ToolDefinition.objects.filter(
                organisation_id=organisation_id,
                status=ToolDefinition.Status.ENABLED,
            ).values_list("name", flat=True)
        }
        missing = [t for t in integration_tools if t not in active]
        req(
            "integration_tools",
            not missing,
            (
                "Bound integration tools resolve to active sources"
                if not missing
                else f"Unknown/inactive integration tools: {missing}"
            ),
        )
    elif integration_tools:
        warn(
            "integration_tools",
            True,
            f"{len(integration_tools)} integration tool binding(s) (org check skipped)",
        )

    sub_agents = config.get("sub_agents") or []
    if sub_agents:
        warn(
            "sub_agents",
            isinstance(sub_agents, list),
            f"{len(sub_agents)} sub-agent(s) configured",
        )

    ready = all(item["ok"] for item in required)
    return {"ready": ready, "required": required, "warnings": warnings}
