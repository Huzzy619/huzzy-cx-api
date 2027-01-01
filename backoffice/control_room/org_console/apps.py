from django.apps import AppConfig


class DcrOrgConsoleConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "backoffice.control_room.org_console"
    label = "dcr_org_console"
    verbose_name = "Org Console"

    def ready(self):
        """Register this unpackaged panel with the Control Room hub.

        Unpackaged apps have no entry point. List this app before
        ``dj_control_room`` in INSTALLED_APPS so the hub sidebar picks it up.
        """

        try:
            from dj_control_room.registry import registry
        except ImportError:
            return

        from .panel import DcrOrgConsolePanel

        registry.register(
            DcrOrgConsolePanel,
            panel_id="dcr_org_console",
        )
