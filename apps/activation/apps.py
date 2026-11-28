from django.apps import AppConfig


class ActivationConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.activation"
    label = "activation"

    def ready(self) -> None:
        from apps.activation import signals  # noqa: F401
