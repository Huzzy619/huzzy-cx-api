from dj_control_room_base.core import PanelConfig

from .tools import registry as tool_registry

# Read this via panel_config.get_settings(), never django.conf.settings directly.
panel_config = PanelConfig(
    settings_key="DCR_ORG_CONSOLE_SETTINGS",
    defaults={
        "LOAD_DEFAULT_CSS": False,
        "EXTRA_CSS": [],
    },
    tools=tool_registry.tools,
)
