from django.urls import path

from . import views

app_name = "dcr_platform_health"

urlpatterns = [
    path("", views.index, name="index"),
    path("outbox/redrive/", views.outbox_redrive, name="outbox_redrive"),
]
