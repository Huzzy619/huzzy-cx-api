from django.urls import path

from . import views

app_name = "dcr_billing_ops"

urlpatterns = [
    path("", views.index, name="index"),
    path(
        "provider-logs/<uuid:log_id>/",
        views.provider_log_detail,
        name="provider_log_detail",
    ),
    path(
        "provider-logs/<uuid:log_id>/retry/",
        views.provider_log_retry,
        name="provider_log_retry",
    ),
    path(
        "orgs/<uuid:org_id>/provision/",
        views.provision_org,
        name="provision_org",
    ),
    path(
        "credits/grant/",
        views.grant_credits,
        name="grant_credits",
    ),
]
