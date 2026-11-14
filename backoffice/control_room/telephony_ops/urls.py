from django.urls import path

from . import views

app_name = "dcr_telephony_ops"

urlpatterns = [
    path("", views.index, name="index"),
    path("trunks/<uuid:trunk_id>/", views.trunk_detail, name="trunk_detail"),
]
