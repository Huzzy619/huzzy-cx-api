"""Permission callables for Unfold sidebar items and backoffice views.

Unfold calls ``permission(request)`` for each sidebar item; the item is hidden
when it returns False.
"""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest

PermissionCheck = Callable[[HttpRequest], bool]


def is_staff(request: HttpRequest) -> bool:
    user = request.user
    return bool(user.is_authenticated and user.is_active and user.is_staff)


def is_superuser(request: HttpRequest) -> bool:
    return is_staff(request) and request.user.is_superuser


def has_any_perm(*perms: str) -> PermissionCheck:
    def _check(request: HttpRequest) -> bool:
        if not is_staff(request):
            return False
        if request.user.is_superuser:
            return True
        return any(request.user.has_perm(perm) for perm in perms)

    return _check


def can_view(*model_labels: str) -> PermissionCheck:
    """Map ``app.model`` labels to the matching ``view_<model>`` permission."""
    perms = []
    for label in model_labels:
        app_label, model_name = label.split(".")
        perms.append(f"{app_label}.view_{model_name}")
    return has_any_perm(*perms)
