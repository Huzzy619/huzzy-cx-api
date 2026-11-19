"""Typed wrapper around Celery's ``shared_task`` decorator.

Celery does not annotate ``shared_task``, so static checkers treat decorated
task functions as ordinary functions and reject the task API (``.delay``,
``.apply_async``). This wrapper keeps Celery's runtime behaviour while exposing
the decorated object as a :class:`celery.app.task.Task`.
"""

from collections.abc import Callable
from typing import Any, cast, overload

from celery import Task
from celery import shared_task as _shared_task


@overload
def shared_task(task: Callable[..., Any], /, **options: Any) -> Task: ...


@overload
def shared_task(**options: Any) -> Callable[..., Task]: ...


def shared_task(
    task: Callable[..., Any] | None = None, /, **options: Any
) -> Task | Callable[..., Task]:
    if task is not None:
        return cast(Task, _shared_task(task, **options))
    return cast(Callable[..., Task], _shared_task(**options))
