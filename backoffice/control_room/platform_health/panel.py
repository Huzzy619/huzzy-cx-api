"""
DJ Control Room panel for Platform Health.

Project (unpackaged) panel. Registered with the hub from AppConfig.ready()
via ``registry.register``, not via a setuptools entry point.
"""

from dj_control_room_base.core import PanelPlugin


class DcrPlatformHealthPanel(PanelPlugin):
    name = "Platform Health"
    description = (
        "Outbox DEAD/FAILED queues, Svix webhook health, and stuck campaign "
        "dial attempts."
    )
    icon = "alert"
    icon_color = "warning"

    app_name = "dcr_platform_health"

    features = [
        {
            "icon": "alert",
            "icon_color": "danger",
            "title": "Outbox triage",
            "description": "Pending, failed, and dead domain events.",
        },
        {
            "icon": "link",
            "icon_color": "warning",
            "title": "Webhook health",
            "description": "Orgs with degraded or disabled Svix delivery.",
        },
        {
            "icon": "radio",
            "icon_color": "info",
            "title": "Stuck dials",
            "description": "Campaign dial attempts stuck past one hour.",
        },
    ]

    def get_config(self):  # type: ignore[override]
        from .conf import panel_config

        return panel_config
