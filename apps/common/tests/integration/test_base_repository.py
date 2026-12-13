"""BaseRepository.update accepts a model instance or an id."""

import pytest
from asgiref.sync import async_to_sync

from apps.common.base_repository import BaseRepository
from apps.organisations.models import Organisation
from testkit import factories

pytestmark = pytest.mark.integration


class _OrganisationRepository(BaseRepository[Organisation]):
    model = Organisation


def test_update_accepts_an_instance_or_an_id(organisation):
    repository = _OrganisationRepository()

    repository.update(organisation, {"name": "By instance"})
    assert Organisation.objects.get(pk=organisation.pk).name == "By instance"

    repository.update(organisation.pk, {"name": "By id"})
    assert Organisation.objects.get(pk=organisation.pk).name == "By id"


def test_aupdate_accepts_an_instance_or_an_id(db):
    organisation = async_to_sync(factories.OrganisationFactory.create)()
    repository = _OrganisationRepository()

    async_to_sync(repository.aupdate)(organisation, {"name": "By instance"})
    assert Organisation.objects.get(pk=organisation.pk).name == "By instance"

    async_to_sync(repository.aupdate)(organisation.pk, {"name": "By id"})
    assert Organisation.objects.get(pk=organisation.pk).name == "By id"
