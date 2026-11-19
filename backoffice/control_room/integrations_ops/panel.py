"""
DJ Control Room panel for Integrations Ops.
"""

from dj_control_room_base.core import PanelPlugin


class DcrIntegrationsOpsPanel(PanelPlugin):
    name = "Integrations Ops"
    description = (
        "Triage integration sources in ERROR, rediscover tool catalogs, and "
        "inspect recent failed tool invocations."
    )
    icon = "link"
    icon_color = "purple"

    app_name = "dcr_integrations_ops"

    features = [
        {
            "icon": "alert",
            "icon_color": "danger",
            "title": "Error sources",
            "description": "Sources stuck in ERROR with last_error_class.",
        },
        {
            "icon": "cog",
            "icon_color": "accent",
            "title": "Rediscover",
            "description": "Re-run catalog sync for a connected source.",
        },
        {
            "icon": "chart",
            "icon_color": "warning",
            "title": "Failed invocations",
            "description": "Recent tool proxy failures, timeouts, and blocks.",
        },
    ]

    def get_config(self):  # type: ignore[override]
        from .conf import panel_config

        return panel_config
