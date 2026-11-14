from django.urls import path

from . import views

app_name = "dcr_integrations_ops"

urlpatterns = [
    path("", views.index, name="index"),
    path("sources/<uuid:source_id>/", views.source_detail, name="source_detail"),
    path(
        "sources/<uuid:source_id>/rediscover/",
        views.source_rediscover,
        name="source_rediscover",
    ),
]
