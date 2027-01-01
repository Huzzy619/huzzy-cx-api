"""Thin BaseService wrappers for integration source reads."""

from typing import Any
from uuid import UUID

from django.http import Http404

from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError
from apps.integrations.repositories import (
    integration_source_repository,
    tool_definition_repository,
)


class ListSourcesService(BaseService):
    def __init__(self, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        return await integration_source_repository.for_organisation(
            self.organisation_id
        )


class GetSourceService(BaseService):
    def __init__(self, organisation_id, source_id: UUID):
        self.organisation_id = organisation_id
        self.source_id = source_id

    async def process(self, *args: Any, **kwargs: Any):
        source = await integration_source_repository.in_organisation(
            organisation_id=self.organisation_id,
            source_id=self.source_id,
        )
        if source is None:
            raise Http404("Integration source not found.")

        return source


class ListSourceToolsService(BaseService):
    def __init__(self, organisation_id, source_id: str | UUID):
        self.organisation_id = organisation_id
        self.source_id = source_id

    async def process(self, *args: Any, **kwargs: Any):
        source = await integration_source_repository.in_organisation(
            organisation_id=self.organisation_id,
            source_id=self.source_id,
        )
        if source is None:
            raise NotFoundError("Not found.")

        return await tool_definition_repository.for_source(source)
