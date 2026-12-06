from django.apps import AppConfig


class CommonConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.common"

    def ready(self) -> None:
        from config.observability import configure_observability

        configure_observability(role="api")

        from apps.common.cache_layer import invalidation

        invalidation.connect()
