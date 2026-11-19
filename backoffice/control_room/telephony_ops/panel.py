"""
DJ Control Room panel for Telephony Ops.

Project (unpackaged) panel. Registered with the hub from AppConfig.ready()
via ``registry.register``, not via a setuptools entry point.
"""

from dj_control_room_base.core import PanelPlugin


class DcrTelephonyOpsPanel(PanelPlugin):
    name = "Telephony Ops"
    description = (
        "Triage SIP trunks, inbound DIDs, and WhatsApp voice connections "
        "with connection errors or pending provision state."
    )
    icon = "radio"
    icon_color = "info"

    app_name = "dcr_telephony_ops"

    features = [
        {
            "icon": "alert",
            "icon_color": "danger",
            "title": "Problem trunks",
            "description": "Filter trunks with error / pending / last_error.",
        },
        {
            "icon": "radio",
            "icon_color": "info",
            "title": "DID lookup",
            "description": "Find inbound numbers and their trunk mapping.",
        },
        {
            "icon": "link",
            "icon_color": "warning",
            "title": "WhatsApp voice",
            "description": "See pending or errored WhatsApp voice links.",
        },
    ]

    def get_config(self):  # type: ignore[override]
        from .conf import panel_config

        return panel_config
