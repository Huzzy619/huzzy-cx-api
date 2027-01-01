"""The page registry Ask Kora navigates by (AK17, ASK-VOICE-50 to 55)."""

from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command

from apps.assistant.context.navigation import (
    MOBILE_EXCLUDED,
    NAVIGATION,
    WEB_EXCLUDED,
    navigation_json,
)
from apps.assistant.management.commands.export_assistant_pages import CLIENT_COPIES

pytestmark = pytest.mark.unit


def test_every_page_has_a_unique_key_and_something_to_say_about_itself():
    keys = [page.key for page in NAVIGATION]
    assert len(keys) == len(set(keys))
    assert all(page.title and len(page.about) > 10 for page in NAVIGATION)


def test_every_page_is_somewhere_the_user_can_go():
    # A page with neither a web nor a phone route could never be opened.
    assert all(page.web_route or page.mobile_route for page in NAVIGATION)


def test_a_route_is_registered_or_excluded_never_both():
    registered = {p.web_route for p in NAVIGATION if p.web_route}
    assert registered.isdisjoint({item.route for item in WEB_EXCLUDED})
    mobile = {p.mobile_route for p in NAVIGATION if p.mobile_route}
    assert mobile.isdisjoint({item.route for item in MOBILE_EXCLUDED})


def test_every_exclusion_says_why():
    assert all(len(item.reason) > 5 for item in (*WEB_EXCLUDED, *MOBILE_EXCLUDED))


def test_the_words_people_use_find_their_page():
    text = {page.key: f"{page.title} {page.about}".lower() for page in NAVIGATION}
    assert "webhooks" in text["webhooks"]
    assert "2fa" in text["settings_security"]
    assert "top up" in text["billing"]
    assert "business hours" in text["settings_contact_centres"]


def test_navigation_is_part_of_the_exported_registry():
    from apps.assistant.context.pages import registry_json

    exported = registry_json()
    assert exported["navigation"] == navigation_json()["navigation"]
    assert len(exported["pages"]) >= 19


@pytest.mark.parametrize("copy", CLIENT_COPIES)
def test_the_client_copies_are_up_to_date(copy):
    # Fails when pages.py or navigation.py changed and the apps lack the new file.
    path = Path(settings.BASE_DIR) / copy
    repo = Path(settings.BASE_DIR).parent / Path(copy).parts[1]
    if not repo.is_dir():
        pytest.skip(f"{repo.name} is not checked out next to this repo")

    call_command("export_assistant_pages", str(path), "--check")
