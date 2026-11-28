"""Analytics API (S27, FLEET-20): server-side figures over the full range."""

from datetime import datetime, timedelta

from django.utils import timezone
from ninja import Router
from ninja.errors import HttpError

from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.interactions.analytics import metrics

router = Router(tags=["analytics"], auth=UniversalAuthBearer())


def _range(frm: str | None, to: str | None) -> tuple[datetime, datetime]:
    try:
        end = datetime.fromisoformat(to) if to else timezone.now()
        start = datetime.fromisoformat(frm) if frm else end - timedelta(days=30)
    except ValueError as exc:
        raise HttpError(
            422, "Dates must be ISO 8601, e.g. 2026-11-01T00:00:00Z."
        ) from exc
    if timezone.is_naive(start):
        start = timezone.make_aware(start)
    if timezone.is_naive(end):
        end = timezone.make_aware(end)
    if start >= end:
        raise HttpError(422, "`from` must be before `to`.")
    return start, end


def _flags(include_simulation: bool, mode: str) -> dict:
    return {"include_simulation": include_simulation, "sample": mode == "sample"}


@router.get("/summary", response=dict, url_name="analytics_summary")
@require_permission(Permission.ANALYTICS_READ)
async def get_summary(
    request,
    from_: str | None = None,
    to: str | None = None,
    compare: str | None = None,
    include_simulation: bool = False,
    mode: str = "real",
):
    frm, end = _range(request.GET.get("from") or from_, to)
    org = request.auth.organisation_id
    current = await metrics.summary(org, frm, end, **_flags(include_simulation, mode))
    body: dict = {"from": frm.isoformat(), "to": end.isoformat(), "current": current}
    if compare == "previous":
        span = end - frm
        previous = await metrics.summary(
            org, frm - span, frm, **_flags(include_simulation, mode)
        )
        body |= {"previous": previous, "delta": metrics.delta(current, previous)}
    return body


@router.get("/escalation-reasons", response=dict)
@require_permission(Permission.ANALYTICS_READ)
async def get_escalation_reasons(
    request, to: str | None = None, include_simulation: bool = False, mode: str = "real"
):
    frm, end = _range(request.GET.get("from"), to)
    items = await metrics.escalation_reasons(
        request.auth.organisation_id, frm, end, **_flags(include_simulation, mode)
    )
    return {"from": frm.isoformat(), "to": end.isoformat(), "items": items}


@router.get("/agents", response=dict)
@require_permission(Permission.ANALYTICS_READ)
async def get_agents(
    request, to: str | None = None, include_simulation: bool = False, mode: str = "real"
):
    frm, end = _range(request.GET.get("from"), to)
    items = await metrics.by_agent(
        request.auth.organisation_id, frm, end, **_flags(include_simulation, mode)
    )
    return {"from": frm.isoformat(), "to": end.isoformat(), "items": items}
