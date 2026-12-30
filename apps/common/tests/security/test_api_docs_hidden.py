"""The full API description, internal routes included, is for developers only."""

import pytest
from django.test import Client

pytestmark = pytest.mark.security


@pytest.mark.parametrize("path", ["/api/v1/docs", "/api/v1/openapi.json"])
def test_the_api_description_is_not_served_by_default(db, path):
    assert Client().get(path).status_code == 404
