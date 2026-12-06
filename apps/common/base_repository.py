"""Generic repository helpers for Django models (Murya-style)."""

import asyncio
import inspect
import logging
import time
from functools import singledispatchmethod, wraps
from typing import Any, TypeVar

from django.db.models import Model, Q, QuerySet
from django.db.utils import OperationalError

T = TypeVar("T", bound=Model)

logger = logging.getLogger(__name__)


_RETRY_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = (0.05, 0.2)


def retry_on_connection_error():
    """Retry DB ops on transient connection failures.

    Works for both sync and ``async def`` methods; the async wrapper sleeps with
    ``asyncio.sleep`` so the event loop is never blocked between attempts.
    """

    def decorator(fn):
        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def async_wrapper(*args, **kwargs):
                for attempt in range(_RETRY_ATTEMPTS):
                    try:
                        return await fn(*args, **kwargs)
                    except OperationalError:
                        if attempt == _RETRY_ATTEMPTS - 1:
                            raise
                        logger.warning("db_retry attempt=%s fn=%s", attempt + 1, fn)
                        await asyncio.sleep(_RETRY_BACKOFF_SECONDS[attempt])

            return async_wrapper

        @wraps(fn)
        def wrapper(*args, **kwargs):
            for attempt in range(_RETRY_ATTEMPTS):
                try:
                    return fn(*args, **kwargs)
                except OperationalError:
                    if attempt == _RETRY_ATTEMPTS - 1:
                        raise
                    logger.warning("db_retry attempt=%s fn=%s", attempt + 1, fn)
                    time.sleep(_RETRY_BACKOFF_SECONDS[attempt])

        return wrapper

    return decorator


class BaseRepository[T: Model]:
    model: type[T]

    @retry_on_connection_error()
    def create(self, **data: Any) -> T:
        return self.model.objects.create(**data)

    @retry_on_connection_error()
    async def acreate(self, **kwargs: Any) -> T:
        return await self.model.objects.acreate(**kwargs)

    @singledispatchmethod
    @retry_on_connection_error()
    def update(self, obj: T, data: dict) -> T:
        for key, value in data.items():
            setattr(obj, key, value)
        obj.save(update_fields=list(data.keys()))
        return obj

    @update.register
    @retry_on_connection_error()
    def _(self, id: object, data: dict) -> T:  # type: ignore[misc]
        obj = self.get(id=id)
        return self.update(obj, data)

    @singledispatchmethod
    @retry_on_connection_error()
    async def aupdate(self, obj: T, data: dict) -> T:
        for key, value in data.items():
            setattr(obj, key, value)
        await obj.asave(update_fields=list(data.keys()))
        return obj

    @aupdate.register
    @retry_on_connection_error()
    async def _(self, id: object, data: dict) -> T:  # type: ignore[misc]
        obj = await self.aget(id=id)
        return await self.aupdate(obj, data)

    @retry_on_connection_error()
    def get(
        self,
        *args: Any,
        related_objects: list[str] | None = None,
        **kwargs: Any,
    ) -> T:
        queryset = self.model.objects
        if related_objects:
            queryset = queryset.select_related(*related_objects)
        return queryset.get(*args, **kwargs)

    @retry_on_connection_error()
    async def aget(
        self,
        *args: Any,
        related_objects: list[str] | None = None,
        **kwargs: Any,
    ) -> T:
        queryset = self.model.objects
        if related_objects:
            queryset = queryset.select_related(*related_objects)
        return await queryset.aget(*args, **kwargs)

    @retry_on_connection_error()
    def find_by_id(self, id: Any) -> T:
        return self.get(id=id)

    @retry_on_connection_error()
    async def afind_by_id(self, id: Any) -> T:
        return await self.aget(id=id)

    @retry_on_connection_error()
    def all(self) -> QuerySet[T]:
        return self.model.objects.all()

    @retry_on_connection_error()
    async def aall(self) -> list[T]:
        return [obj async for obj in self.model.objects.all()]

    @retry_on_connection_error()
    def filter(
        self,
        q_objects: Q | None = None,
        related_objects: list[str] | None = None,
        prefetch_related_objects: list[str] | None = None,
        **kwargs: Any,
    ) -> QuerySet[T]:
        if q_objects is None:
            q_objects = Q()
        qs = self.model.objects.filter(q_objects, **kwargs)
        if related_objects:
            qs = qs.select_related(*related_objects)
        if prefetch_related_objects:
            qs = qs.prefetch_related(*prefetch_related_objects)
        return qs

    def afilter(
        self,
        q_objects: Q | None = None,
        related_objects: list[str] | None = None,
        prefetch_related_objects: list[str] | None = None,
        **kwargs: Any,
    ) -> QuerySet[T]:
        """Lazy QuerySet for async iteration (``async for``); no I/O here."""

        return self.filter(
            q_objects=q_objects,
            related_objects=related_objects,
            prefetch_related_objects=prefetch_related_objects,
            **kwargs,
        )

    @retry_on_connection_error()
    async def alist(self, **kwargs: Any) -> list[T]:
        return [obj async for obj in self.filter(**kwargs)]

    @retry_on_connection_error()
    def filter_first(
        self,
        related_objects: list[str] | None = None,
        prefetch_related_objects: list[str] | None = None,
        q_objects: Q | None = None,
        **kwargs: Any,
    ) -> T | None:
        qs = self.filter(q_objects=q_objects, **kwargs)
        if related_objects:
            qs = qs.select_related(*related_objects)
        if prefetch_related_objects:
            qs = qs.prefetch_related(*prefetch_related_objects)
        return qs.first()

    @retry_on_connection_error()
    async def afilter_first(
        self,
        related_objects: list[str] | None = None,
        prefetch_related_objects: list[str] | None = None,
        q_objects: Q | None = None,
        **kwargs: Any,
    ) -> T | None:
        qs = self.filter(q_objects=q_objects, **kwargs)
        if related_objects:
            qs = qs.select_related(*related_objects)
        if prefetch_related_objects:
            qs = qs.prefetch_related(*prefetch_related_objects)
        return await qs.afirst()

    @retry_on_connection_error()
    def get_or_create(
        self, defaults: dict | None = None, **kwargs: Any
    ) -> tuple[T, bool]:
        return self.model.objects.get_or_create(defaults=defaults, **kwargs)

    @retry_on_connection_error()
    async def aget_or_create(
        self, defaults: dict | None = None, **kwargs: Any
    ) -> tuple[T, bool]:
        return await self.model.objects.aget_or_create(defaults=defaults, **kwargs)

    @retry_on_connection_error()
    def count(self, **kwargs: Any) -> int:
        return self.filter(**kwargs).count()

    @retry_on_connection_error()
    async def acount(self, **kwargs: Any) -> int:
        return await self.model.objects.filter(**kwargs).acount()

    @retry_on_connection_error()
    def exists(self, **kwargs: Any) -> bool:
        return self.filter(**kwargs).exists()

    @retry_on_connection_error()
    async def aexists(self, **kwargs: Any) -> bool:
        return await self.model.objects.filter(**kwargs).aexists()

    @retry_on_connection_error()
    def delete(self, **kwargs: Any) -> tuple[int, dict[str, int]]:
        return self.filter(**kwargs).delete()

    @retry_on_connection_error()
    async def adelete(self, **kwargs: Any) -> tuple[int, dict[str, int]]:
        return await self.model.objects.filter(**kwargs).adelete()

    # Bulk writes send no model signals, so these tell the cache layer
    # (``apps.common.cache_layer``) which rows changed. Prefer them to
    # ``QuerySet.update`` / ``bulk_update`` on any model a cache reads.

    @retry_on_connection_error()
    def update_where(self, data: dict, **filters: Any) -> int:
        from apps.common.cache_layer import notify_changed

        rows = list(self.model.objects.filter(**filters))
        updated = self.model.objects.filter(pk__in=[row.pk for row in rows]).update(
            **data
        )
        for row in rows:
            for key, value in data.items():
                setattr(row, key, value)
        notify_changed(self.model, rows)
        return updated

    @retry_on_connection_error()
    def bulk_update(self, objs: list[T], fields: list[str]) -> int:
        from apps.common.cache_layer import notify_changed

        updated = self.model.objects.bulk_update(objs, fields)
        notify_changed(self.model, objs)
        return updated

    @retry_on_connection_error()
    def lock(self, **kwargs: Any) -> QuerySet[T]:
        return self.model.objects.select_for_update().filter(**kwargs)

    @retry_on_connection_error()
    def lock_self(self, obj: T) -> T:
        return self.model.objects.select_for_update().get(pk=obj.pk)
