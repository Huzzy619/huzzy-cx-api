"""Keeping cached data in step with the database.

Three ways to react to a change (each repository picks what suits its data):

1. Delete the entry; the next read rebuilds it (``repository.invalidate(ident)``).
2. Bump a collection's generation: every list, page and filter variant of it is
   retired with one INCR and expires unread (``repository.invalidate()`` on a
   repository with ``generation`` set).
3. Update in place, for exact cheap changes such as marking a token revoked.

Changes are noticed through model signals. An app declares, in
``apps/<app>/cache/invalidators.py``, which models affect which caches:

    @invalidates_on(OrganisationMembership)
    def membership_changed(membership, *, deleted):
        members_cache.invalidate(scope_id=membership.organisation_id)

``CommonConfig.ready`` imports those modules and connects one receiver per
model. ``QuerySet.update``, ``bulk_create`` and ``bulk_update`` send no
signals: write through ``BaseRepository.update_where`` / ``bulk_update`` (which
call ``notify_changed``) or call ``notify_changed`` yourself.
"""

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable

from django.db import transaction
from django.db.models import Model
from django.db.models.signals import post_delete, post_save
from django.utils.module_loading import autodiscover_modules

logger = logging.getLogger("apps.common.cache_layer")

Handler = Callable[..., None]

_handlers: dict[type[Model], list[Handler]] = defaultdict(list)
_skips_created: set[Handler] = set()


def run_now_and_after_commit(forget: Callable[[], None]) -> None:
    """Run ``forget`` now and, inside a transaction, again after it commits.

    Now: readers inside the same transaction (and tests, which never commit)
    stop seeing the old value. After commit: anything another request rebuilt
    from the old rows in the meantime is dropped too. A rollback leaves only
    a harmless extra miss.
    """

    _safely(forget)
    if transaction.get_connection().in_atomic_block:
        transaction.on_commit(lambda: _safely(forget))


def invalidates_on(
    *models: type[Model], skip_created: bool = False
) -> Callable[[Handler], Handler]:
    """Register ``handler(instance, *, deleted)`` for saves and deletes of models.

    ``skip_created``: a brand-new row cannot be in a cache keyed by its own id,
    so entity caches skip inserts. Collection caches must not (a new row
    changes the list).
    """

    def register(handler: Handler) -> Handler:
        if skip_created:
            _skips_created.add(handler)

        for model in models:
            if handler not in _handlers[model]:
                _handlers[model].append(handler)

        return handler

    return register


def notify_changed(
    model: type[Model], instances: Iterable[Model], *, deleted: bool = False
) -> None:
    """Run the invalidators for rows written without signals (bulk writes)."""

    for instance in instances:
        _dispatch(model, instance, deleted=deleted)


def connect() -> None:
    """Import every app's invalidators and listen to the models they name."""

    autodiscover_modules("cache.invalidators")
    for model in list(_handlers):
        uid = f"cache_layer.{model._meta.label}"
        post_save.connect(
            _on_save, sender=model, dispatch_uid=f"{uid}.save", weak=False
        )
        post_delete.connect(
            _on_delete, sender=model, dispatch_uid=f"{uid}.delete", weak=False
        )


def registered_models() -> list[type[Model]]:
    return list(_handlers)


def _on_save(sender, instance, created=False, **kwargs) -> None:
    _dispatch(sender, instance, deleted=False, created=created)


def _on_delete(sender, instance, **kwargs) -> None:
    _dispatch(sender, instance, deleted=True)


def _dispatch(
    model: type[Model], instance: Model, *, deleted: bool, created: bool = False
) -> None:
    for handler in _handlers.get(model, ()):
        if created and handler in _skips_created:
            continue
        _safely(lambda handler=handler: handler(instance, deleted=deleted))


def _safely(action: Callable[[], None]) -> None:
    # A cache problem must never fail the write that triggered it.
    try:
        action()
    except Exception:  # noqa: BLE001
        logger.warning("cache_invalidation_failed", exc_info=True)


# --------------------------------------------------------------------- purging


def purge_organisation(organisation_id) -> int:
    """Drop everything cached for one organisation (support tooling)."""

    from apps.common.cache_layer import keys
    from apps.common.cache_layer.backends import redis_backend

    return redis_backend.delete_pattern(keys.org_pattern(organisation_id))


def purge_pattern(pattern: str) -> int:
    """Drop matching keys from both backends (the auth backend included)."""

    from apps.common.cache_layer.backends import django_backend, redis_backend

    return redis_backend.delete_pattern(pattern) + django_backend.delete_pattern(
        pattern
    )
