"""
DJ Control Room panel for Org Console.

Project (unpackaged) panel. Registered with the hub from AppConfig.ready()
via ``registry.register``, not via a setuptools entry point.
"""

from dj_control_room_base.core import PanelPlugin


class DcrOrgConsolePanel(PanelPlugin):
    name = "Org Console"
    description = (
        "Look up organisations and investigate interactions: memberships, "
        "billing, trunks, DIDs, sessions, routing, and tool calls."
    )
    icon = "layers"
    icon_color = "accent"

    app_name = "dcr_org_console"

    features = [
        {
            "icon": "layers",
            "icon_color": "accent",
            "title": "Tenant lookup",
            "description": "Search organisations and open a support snapshot.",
        },
        {
            "icon": "radio",
            "icon_color": "info",
            "title": "Telephony context",
            "description": "See SIP trunks and inbound DIDs for the tenant.",
        },
        {
            "icon": "chart",
            "icon_color": "success",
            "title": "Billing snapshot",
            "description": "Credit wallet and Lago customer link at a glance.",
        },
        {
            "icon": "alert",
            "icon_color": "warning",
            "title": "Interaction investigation",
            "description": "Sessions, routing, tools, events, and media by UUID.",
        },
    ]

    def get_config(self):  # type: ignore[override]
        from .conf import panel_config

        return panel_config
