"""Phone-only endpoints under ``/{org}/mobile``.

``/home`` and ``/reports`` (M11, MOB-BE-52); ``/widgets/summary`` (M12, MOB-BE-53).
"""

from uuid import UUID

from django.http import HttpResponse
from ninja import Router

from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.mobile import home as service
from apps.mobile import widgets
from apps.mobile.schemas import (
    HomeOut,
    Period,
    ReportsOut,
    WidgetKind,
    WidgetSummaryOut,
)

router = Router(tags=["mobile"], auth=UniversalAuthBearer(allow_api_keys=False))


@router.get("/home", response=HomeOut)
@require_permission(Permission.ANALYTICS_READ)
async def get_home(request, period: Period = "today"):
    """Owner and admin Home in one small response.

    Used by: mobile Home.
    """

    return await service.home(request.auth, period)


@router.get("/reports", response=ReportsOut)
@require_permission(Permission.ANALYTICS_READ)
async def get_reports(request, period: Period = "7d"):
    """A period's results in one small response.

    Used by: mobile Reports.
    """

    return await service.reports(request.auth, period)


@router.get("/widgets/summary", response=WidgetSummaryOut)
async def get_widget_summary(
    request, response: HttpResponse, kind: WidgetKind, queue_id: UUID | None = None
):
    """What a home-screen widget shows. Each kind checks its own permission.

    Used by: mobile home-screen widgets, Home and Floor.
    """

    response["Cache-Control"] = "private, max-age=60"
    return await widgets.summary(request.auth, kind, queue_id)
