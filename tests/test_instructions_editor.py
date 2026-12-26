"""Instructions keep their Markdown through the admin's rich text editor."""

import pytest

from apps.activation.starting_templates import STARTING_TEMPLATES
from backoffice.instructions_editor import InstructionsField, to_html, to_markdown

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("row", STARTING_TEMPLATES, ids=lambda row: row["key"])
def test_opening_and_saving_changes_nothing(row):
    text = row["system_prompt"].strip()
    assert to_markdown(to_html(text)) == text
    assert not InstructionsField().has_changed(text, to_html(text))


@pytest.mark.parametrize(
    ("html", "markdown"),
    [
        ("<div>One<br><br>Two</div>", "One\n\nTwo"),
        ("<h1>Rules</h1><ul><li>A</li><li>B</li></ul>", "# Rules\n\n- A\n- B"),
        ("<ol><li>A<ul><li>B</li></ul></li><li>C</li></ol>", "1. A\n   - B\n2. C"),
        ("<p><strong>Lost card: </strong>act</p>", "**Lost card:** act"),
        ("<p>5 &lt; 6 &amp; <em>so</em><strong> </strong></p>", "5 < 6 & *so*"),
        ("<p><a href='https://x.test'>link</a> <u>here</u></p>", "link here"),
        # Markdown someone pasted in as text still works.
        ("<div># Goal<br>- Help</div>", "# Goal\n- Help"),
        ("<div><br></div>", ""),
    ],
)
def test_what_the_editor_sends_becomes_markdown(html, markdown):
    assert to_markdown(html) == markdown


def test_text_is_never_run_as_html():
    text = "Never read out <script>alert(1)</script> or snake_case_names."
    assert "<script>" not in to_html(text)
    assert to_markdown(to_html(text)) == text
