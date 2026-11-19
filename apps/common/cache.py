"""Django cache with async API accepted by the type checker.

Django's async cache methods (``aget``, ``aadd``, ``aset``, ``adelete``,
``aincr``, ``adecr``, ``atouch``, ``aclear``) are valid at runtime but are not
declared by ``django-types``. Import ``cache`` from here when a module uses the
async surface so Pyright does not reject those calls.
"""

from typing import Any

from django.core.cache import cache as _cache

cache: Any = _cache
