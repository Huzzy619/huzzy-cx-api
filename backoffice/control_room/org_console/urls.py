from django.urls import path

from . import views

app_name = "dcr_org_console"

urlpatterns = [
    path("", views.index, name="index"),
    path("org/<uuid:org_id>/", views.detail, name="detail"),
    path(
        "interactions/<uuid:interaction_id>/",
        views.interaction_detail,
        name="interaction_detail",
    ),
]
