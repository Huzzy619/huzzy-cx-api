"""Abstract application service entrypoint (Murya-style)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class BaseService(ABC):
    """Domain/application service with a single async entrypoint."""

    @abstractmethod
    async def process(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError
