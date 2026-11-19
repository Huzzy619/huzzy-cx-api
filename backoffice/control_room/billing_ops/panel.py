"""
DJ Control Room panel for Billing Ops.

Project (unpackaged) panel. Registered with the hub from AppConfig.ready()
via ``registry.register``, not via a setuptools entry point.
"""

from dj_control_room_base.core import PanelPlugin


class DcrBillingOpsPanel(PanelPlugin):
    name = "Billing Ops"
    description = (
        "Triage Paystack/Lago ProviderLogs, payment intents, and Lago "
        "provisioning gaps for organisations."
    )
    icon = "chart"
    icon_color = "success"

    app_name = "dcr_billing_ops"

    features = [
        {
            "icon": "alert",
            "icon_color": "warning",
            "title": "Unresolved webhooks",
            "description": "Retry Paystack and Lago ProviderLog processing.",
        },
        {
            "icon": "chart",
            "icon_color": "success",
            "title": "Payment intents",
            "description": "Inspect checkout status against Lago invoices.",
        },
        {
            "icon": "cog",
            "icon_color": "accent",
            "title": "Provision Lago",
            "description": "Create customer / subscription / wallet for an org.",
        },
    ]

    def get_config(self):  # type: ignore[override]
        from .conf import panel_config

        return panel_config
