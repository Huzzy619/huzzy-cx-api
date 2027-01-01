"""Every email renders standalone (HTML and text) and matches its snapshot.

Run with ``UPDATE_SNAPSHOTS=1`` to rewrite snapshots after an intended change.
"""

import os
import re
from pathlib import Path

import pytest
from django.test import override_settings

from apps.notifications.messaging.email.handlers.base_sender import render_email
from apps.notifications.messaging.notifications.observers import render_sms
from apps.notifications.messaging.notifications.schema import SMSConfig
from apps.notifications.messaging.preview import EMAIL_FIXTURES, SMS_FIXTURES

pytestmark = pytest.mark.unit

TEMPLATES = Path(__file__).resolve().parents[2] / "templates"
SNAPSHOTS = Path(__file__).resolve().parent / "snapshots"
STABLE = dict(FRONTEND_URL="https://app.kora.test", BRAND_LOGO_URL="")
UNRENDERED = re.compile(r"{{|}}|{%|%}")


def _email_templates() -> set[str]:
    root = TEMPLATES / "emails"
    return {
        str(path.relative_to(root).with_suffix("")) for path in root.rglob("*.html")
    }


def _check_snapshot(name: str, rendered: str) -> None:
    path = SNAPSHOTS / name
    if os.environ.get("UPDATE_SNAPSHOTS") or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered)
        return

    assert rendered == path.read_text(), (
        f"{name} changed; rerun with UPDATE_SNAPSHOTS=1"
    )


def _render(template: str) -> tuple[str, str]:
    with override_settings(**STABLE):
        context = {**EMAIL_FIXTURES[template]["context"], "year": 2026}
        return render_email(template, context)


def test_every_template_has_a_fixture_and_a_text_pair():
    templates = _email_templates()
    assert templates == set(EMAIL_FIXTURES)

    for template in templates:
        assert (TEMPLATES / "emails" / f"{template}.txt").exists(), template


@pytest.mark.parametrize("template", sorted(EMAIL_FIXTURES))
def test_templates_are_standalone_documents(template):
    source = (TEMPLATES / "emails" / f"{template}.html").read_text()
    assert "{% extends" not in source
    assert "{% include" not in source
    assert "<style" not in source.lower(), "styles must be inline"
    assert source.lstrip().lower().startswith("<!doctype html")
    assert 'role="presentation"' in source


@pytest.mark.parametrize("template", sorted(EMAIL_FIXTURES))
def test_email_renders_html_and_text(template):
    html, text = _render(template)
    assert not UNRENDERED.search(html), template
    assert not UNRENDERED.search(text), template
    assert "</html>" in html.lower()
    assert text.strip()

    for key in ("code", "invoice_number", "amount"):
        value = EMAIL_FIXTURES[template]["context"].get(key)
        if isinstance(value, str) and value:
            assert value in html, f"{key} missing from {template}.html"
            assert value in text, f"{key} missing from {template}.txt"

    _check_snapshot(f"{template}.html", html)
    _check_snapshot(f"{template}.txt", text)


def test_html_is_escaped():
    with override_settings(**STABLE):
        html, _ = render_email(
            "auth/login_otp",
            {**EMAIL_FIXTURES["auth/login_otp"]["context"], "first_name": "<b>x</b>"},
        )

    assert "<b>x</b>" not in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html


@pytest.mark.parametrize("template", sorted(SMS_FIXTURES))
def test_sms_templates_render_short_messages(template):
    with override_settings(**STABLE):
        text = render_sms(SMSConfig(template=template), SMS_FIXTURES[template])

    assert SMS_FIXTURES[template]["code"] in text
    assert not UNRENDERED.search(text)
    assert len(text) <= 160
    assert len(text) <= 160
    assert len(text) <= 160
