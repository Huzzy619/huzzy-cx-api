"""Generic repository helpers for Django models (Murya-style)."""

from __future__ import annotations

from functools import singledispatchmethod, wraps
from typing import Any, TypeVar

from django.db.models import Model, Q, QuerySet
from django.db.utils import OperationalError

T = TypeVar("T", bound=Model)


def retry_on_connection_error():
    """Retry DB ops on transient connection failures.

    Uses tenacity when installed; otherwise a small inline retry.
    """
    try:
        import logging

        from tenacity import (
            before_sleep_log,
            retry,
            retry_if_exception_type,
            stop_after_attempt,
            wait_exponential,
        )

        return retry(
            stop=stop_after_attempt(3),
            wait=wait_exponential(multiplier=5, min=5, max=30),
            retry=retry_if_exception_type(OperationalError),
            reraise=True,
            before_sleep=before_sleep_log(logging.getLogger(__name__), logging.WARNING),
        )
    except ImportError:

        def decorator(fn):
            @wraps(fn)
            def wrapper(*args, **kwargs):
                last: Exception | None = None
                for _ in range(3):
                    try:
                        return fn(*args, **kwargs)
                    except OperationalError as exc:
                        last = exc
                assert last is not None
                raise last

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
    async def aget(self, **kwargs: Any) -> T:
        return await self.model.objects.aget(**kwargs)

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

    @retry_on_connection_error()
    async def afilter(
        self,
        q_objects: Q | None = None,
        related_objects: list[str] | None = None,
        prefetch_related_objects: list[str] | None = None,
        **kwargs: Any,
    ) -> QuerySet[T]:
        return self.filter(
            q_objects=q_objects,
            related_objects=related_objects,
            prefetch_related_objects=prefetch_related_objects,
            **kwargs,
        )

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

    @retry_on_connection_error()
    def lock(self, **kwargs: Any) -> QuerySet[T]:
        return self.model.objects.select_for_update().filter(**kwargs)

    @retry_on_connection_error()
    def lock_self(self, obj: T) -> T:
        return self.model.objects.select_for_update().get(pk=obj.pk)
