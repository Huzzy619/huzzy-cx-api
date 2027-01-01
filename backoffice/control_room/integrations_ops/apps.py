from django.apps import AppConfig


class DcrIntegrationsOpsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "backoffice.control_room.integrations_ops"
    label = "dcr_integrations_ops"
    verbose_name = "Integrations Ops"

    def ready(self):
        """Register this unpackaged panel with the Control Room hub.

        Unpackaged apps have no entry point. List this app before
        ``dj_control_room`` in INSTALLED_APPS so the hub sidebar picks it up.
        """

        try:
            from dj_control_room.registry import registry
        except ImportError:
            return

        from .panel import DcrIntegrationsOpsPanel

        registry.register(
            DcrIntegrationsOpsPanel,
            panel_id="dcr_integrations_ops",
        )
