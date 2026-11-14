"""Backoffice pages, mounted at /admin/ ahead of admin.site.urls."""

from django.urls import path

from backoffice import views
from backoffice.sections.catalog import SECTIONS

urlpatterns = [
    path(
        "dashboard/refresh/",
        views.cache_refresh,
        name="backoffice-cache-refresh",
    ),
    *[
        path(
            f"dashboard/{section.slug}/",
            views.section_dashboard,
            {"slug": section.slug},
            name=section.url_name,
        )
        for section in SECTIONS
    ],
]
