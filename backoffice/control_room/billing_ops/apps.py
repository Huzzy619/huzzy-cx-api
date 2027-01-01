from django.apps import AppConfig


class DcrBillingOpsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "backoffice.control_room.billing_ops"
    label = "dcr_billing_ops"
    verbose_name = "Billing Ops"

    def ready(self):
        """Register this unpackaged panel with the Control Room hub.

        Unpackaged apps have no entry point. List this app before
        ``dj_control_room`` in INSTALLED_APPS so the hub sidebar picks it up.
        """

        try:
            from dj_control_room.registry import registry
        except ImportError:
            return

        from .panel import DcrBillingOpsPanel

        registry.register(
            DcrBillingOpsPanel,
            panel_id="dcr_billing_ops",
        )
