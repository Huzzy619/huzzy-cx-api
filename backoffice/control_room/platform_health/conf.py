from dj_control_room_base.core import PanelConfig

from .tools import registry as tool_registry

panel_config = PanelConfig(
    settings_key="DCR_PLATFORM_HEALTH_SETTINGS",
    defaults={
        "LOAD_DEFAULT_CSS": False,
        "EXTRA_CSS": [],
    },
    tools=tool_registry.tools,
)
