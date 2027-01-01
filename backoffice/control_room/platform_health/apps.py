from django.apps import AppConfig


class DcrPlatformHealthConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "backoffice.control_room.platform_health"
    label = "dcr_platform_health"
    verbose_name = "Platform Health"

    def ready(self):
        """Register this unpackaged panel with the Control Room hub.

        Unpackaged apps have no entry point. List this app before
        ``dj_control_room`` in INSTALLED_APPS so the hub sidebar picks it up.
        """

        try:
            from dj_control_room.registry import registry
        except ImportError:
            return

        from .panel import DcrPlatformHealthPanel

        registry.register(
            DcrPlatformHealthPanel,
            panel_id="dcr_platform_health",
        )
