from django.apps import AppConfig


class DcrTelephonyOpsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "backoffice.control_room.telephony_ops"
    label = "dcr_telephony_ops"
    verbose_name = "Telephony Ops"

    def ready(self):
        """Register this unpackaged panel with the Control Room hub.

        Unpackaged apps have no entry point. List this app before
        ``dj_control_room`` in INSTALLED_APPS so the hub sidebar picks it up.
        """

        try:
            from dj_control_room.registry import registry
        except ImportError:
            return

        from .panel import DcrTelephonyOpsPanel

        registry.register(
            DcrTelephonyOpsPanel,
            panel_id="dcr_telephony_ops",
        )
