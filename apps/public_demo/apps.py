from django.apps import AppConfig


class PublicDemoConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.public_demo"
    label = "public_demo"
    verbose_name = "Home page demo"
