"""One page envelope for every list."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from django.db.models import QuerySet
from ninja import Field, Schema
from ninja.pagination import PageNumberPagination


class PageQuery(Schema):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class PageBody(Schema):
    items: list[Any]
    count: int
    page: int
    page_size: int


def _ordered(queryset):
    model = getattr(queryset, "model", None)
    if model is None:
        return queryset

    names = {field.name for field in model._meta.concrete_fields}
    if "created_at" in names and "id" in names:
        return queryset.order_by("-created_at", "id")

    return queryset


@dataclass(frozen=True)
class PagedRows:
    """A list whose rows are only built for the page being shown.

    Return this instead of a finished list when a row needs more than its own
    columns. ``build`` turns one page of ``queryset`` into the response rows, so
    the cost does not grow with the length of the list. ``count`` replaces the
    exact count, for a list where that is slow.
    """

    queryset: QuerySet
    build: Callable[[list], Awaitable[list]] | None = None
    count: Callable[[], Awaitable[int]] | None = None

    async def slice(self, offset: int, limit: int) -> list:
        rows = [row async for row in _ordered(self.queryset)[offset : offset + limit]]
        return await self.build(rows) if self.build else rows

    async def total(self) -> int:
        if self.count:
            return await self.count()
        return await self.queryset.acount()


class PageEnvelope(PageNumberPagination):
    class Input(PageQuery):  # type: ignore[override]
        pass

    class Output(PageBody):  # type: ignore[override]
        pass

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(page_size=20, max_page_size=100, **kwargs)

    def _page(self, queryset, pagination: PageQuery) -> dict:
        max_size = self.max_page_size if self.max_page_size is not None else 100
        page_size = min(pagination.page_size, max_size)
        page = pagination.page
        offset = (page - 1) * page_size
        prepared = _ordered(queryset)
        if isinstance(prepared, QuerySet):
            count = prepared.count()
            items = prepared[offset : offset + page_size]
        else:
            count = len(prepared)
            items = prepared[offset : offset + page_size]

        return {
            "items": items,
            "count": count,
            "page": page,
            "page_size": page_size,
        }

    def paginate_queryset(self, queryset, pagination: PageQuery, request, **params):  # type: ignore[override]
        return self._page(queryset, pagination)

    async def apaginate_queryset(  # type: ignore[override]
        self, queryset, pagination: PageQuery, request, **params
    ):
        max_size = self.max_page_size if self.max_page_size is not None else 100
        page_size = min(pagination.page_size, max_size)
        page = pagination.page
        offset = (page - 1) * page_size
        prepared = _ordered(queryset)
        if isinstance(prepared, PagedRows):
            count = await prepared.total()
            items = await prepared.slice(offset, page_size)
        elif isinstance(prepared, QuerySet):
            count = await prepared.acount()
            items = [obj async for obj in prepared[offset : offset + page_size]]
        else:
            count = len(prepared)
            items = prepared[offset : offset + page_size]

        return {
            "items": items,
            "count": count,
            "page": page,
            "page_size": page_size,
        }


def envelope(request, rows):
    """Page a list on a route that already has a UUID path parameter."""

    def _int(name: str, default: int) -> int:
        raw = request.GET.get(name)
        if raw in (None, ""):
            return default

        try:
            return int(raw)
        except TypeError, ValueError:
            return default

    pagination = PageQuery(
        page=max(_int("page", 1), 1),
        page_size=min(max(_int("page_size", 20), 1), 100),
    )
    return PageEnvelope().paginate_queryset(rows, pagination, request)
