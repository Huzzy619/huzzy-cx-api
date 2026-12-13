"""URL configuration for Kora CX."""

from django.contrib import admin
from django.urls import include, path

from apps.assistant.views.agui import agui_view
from apps.notifications.views.preview import preview_index, preview_template
from config.api import api
from config.health import healthz, readyz

urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("readyz", readyz, name="readyz"),
    path(
        "internal/messaging/preview/",
        preview_index,
        name="messaging-preview-index",
    ),
    path(
        "internal/messaging/preview/<path:template>",
        preview_template,
        name="messaging-preview",
    ),
    # Django Control Room — must mount before admin catch-all
    path("admin/dj-control-room-base/", include("dj_control_room_base.urls")),
    path("admin/dj-redis-panel/", include("dj_redis_panel.urls")),
    path("admin/dj-cache-panel/", include("dj_cache_panel.urls")),
    path("admin/dj-celery-panel/", include("dj_celery_panel.urls")),
    path(
        "admin/dcr-org-console/",
        include("backoffice.control_room.org_console.urls"),
    ),
    path(
        "admin/dcr-billing-ops/",
        include("backoffice.control_room.billing_ops.urls"),
    ),
    path(
        "admin/dcr-telephony-ops/",
        include("backoffice.control_room.telephony_ops.urls"),
    ),
    path(
        "admin/dcr-platform-health/",
        include("backoffice.control_room.platform_health.urls"),
    ),
    path(
        "admin/dcr-integrations-ops/",
        include("backoffice.control_room.integrations_ops.urls"),
    ),
    path("admin/dj-control-room/", include("dj_control_room.urls")),
    # Backoffice dashboards — before the admin catch-all
    path("admin/", include("backoffice.urls")),
    path("admin/", admin.site.urls),
    # Ask Kora AG-UI endpoint: a plain async view (streams; not a Ninja route).
    path("api/v1/assistant/agui", agui_view, name="assistant-agui"),
    path("api/v1/", api.urls),
]
