"""Agent instructions in the admin: Markdown when saved, formatted on screen.

The agent reads Markdown, while Unfold's rich text editor works in HTML. This
field turns one into the other, for the formatting the studio also shows:
headings, bold, italic and nested lists. Anything else is kept as plain text.
"""

import re
from html.parser import HTMLParser

from django import forms
from markdown_it import MarkdownIt
from unfold.contrib.forms.widgets import WysiwygWidget

_MARKDOWN = MarkdownIt("zero", {"breaks": True}).enable(
    ["heading", "list", "emphasis", "newline"]
)
_HEADINGS = {f"h{level}": "#" * level for level in range(1, 7)}
_BLOCKS = {"p", "div", "blockquote", "pre", *_HEADINGS}
_LISTS = {"ul", "ol"}
_BOLD = re.compile(r"\*\*(\s*)([^*]*?)(\s*)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*(?!\*)(\s*)([^*]*?)(\s*)(?<!\*)\*(?!\*)")
_SIGNS = {"strong": "**", "b": "**", "em": "*", "i": "*"}


def to_html(markdown: str) -> str:
    return _MARKDOWN.render(markdown)


class _MarkdownWriter(HTMLParser):
    """Collects one line of Markdown per block and per list item."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, str]] = []  # ("list" or "text", Markdown)
        self.text = ""
        self.prefix = ""
        self.lists: list[dict] = []

    def handle_starttag(self, tag, attrs):
        """Start the Markdown for an HTML tag.

        Lists keep a stack, because an inner list is indented by the width of the sign
        above it ("10. " is wider than "- ").
        """

        if tag in _LISTS:
            self._finish()
            above = self.lists[-1]["inner"] if self.lists else ""
            self.lists.append({"tag": tag, "count": 0, "margin": above, "inner": above})
        elif tag == "li" and self.lists:
            self._finish()
            row = self.lists[-1]
            row["count"] += 1
            sign = f"{row['count']}. " if row["tag"] == "ol" else "- "
            row["inner"] = row["margin"] + " " * len(sign)
            self.prefix = row["margin"] + sign
        elif tag in _BLOCKS:
            self._finish()
            if tag in _HEADINGS:
                self.prefix = f"{_HEADINGS[tag]} "
        elif tag == "br":
            self.text += "\n"
        else:
            self.text += _SIGNS.get(tag, "")

    def handle_endtag(self, tag):
        if tag in _LISTS and self.lists:
            self._finish()
            self.lists.pop()
        elif tag == "li" or tag in _BLOCKS:
            self._finish()
        else:
            self.text += _SIGNS.get(tag, "")

    def handle_data(self, data):
        # Line breaks between tags are only how the HTML is laid out.
        self.text += re.sub(r"\s+", " ", data)

    def _finish(self):
        lines = [line.strip() for line in _tidy_signs(self.text).split("\n")]
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
        self.text = ""

        if not text:
            return
        if self.lists:
            text = text.replace("\n", f"\n{self.lists[-1]['inner']}")

        self.blocks.append(("list" if self.lists else "text", self.prefix + text))
        self.prefix = ""

    def markdown(self) -> str:
        self._finish()
        out = ""
        previous = None
        for kind, text in self.blocks:
            if previous:
                out += "\n" if kind == previous == "list" else "\n\n"

            out += text
            previous = kind

        return out


def _tidy_signs(text: str) -> str:
    """Spaces just inside bold or italic would stop it being read as such."""

    return _ITALIC.sub(_outside("*"), _BOLD.sub(_outside("**"), text))


def _outside(sign: str):
    def move(match) -> str:
        before, inner, after = match.groups()
        return f"{before}{sign}{inner}{sign}{after}" if inner else before + after

    return move


def to_markdown(html: str) -> str:
    writer = _MarkdownWriter()
    writer.feed(html)
    writer.close()

    return writer.markdown()


class InstructionsWidget(WysiwygWidget):
    """Unfold's editor, offering only the formatting an agent's instructions keep."""

    template_name = "backoffice/widgets/instructions.html"

    # Django merges this with the parent's Media, so it does not inherit from it.
    class Media:  # pyright: ignore[reportIncompatibleVariableOverride]
        js = ("backoffice/js/instructions-editor.js",)


class InstructionsField(forms.CharField):
    widget = InstructionsWidget

    def prepare_value(self, value):
        return to_html(value) if isinstance(value, str) else value

    def bound_data(self, data, initial):
        return self.to_python(data)

    def to_python(self, value):
        return to_markdown(value or "")

    def has_changed(self, initial, data):
        return (initial or "").strip() != self.to_python(data)
