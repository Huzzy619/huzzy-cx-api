"""The shared secret redactor and its optional limits."""

import pytest

from apps.common.redaction import redact

pytestmark = pytest.mark.unit


def test_secret_keys_are_dropped_at_any_depth_and_in_any_case():
    value = {"Token": "x", "items": [{"PASSWORD": "x", "name": "Ada"}], 1: "kept"}
    assert redact(value) == {"items": [{"name": "Ada"}], 1: "kept"}


def test_nothing_is_cut_without_limits():
    value = {"rows": list(range(50)), "text": "a" * 900}
    assert redact(value) == value


def test_limits_cap_lists_strings_and_depth():
    value = {"rows": list(range(5)), "text": "abcdef", "a": {"b": {"c": 1}}}
    assert redact(value, max_items=2, max_chars=3, max_depth=2) == {
        "rows": [0, 1],
        "text": "abc",
        "a": {"b": {"c": None}},
    }


def test_clean_text_rewrites_strings_but_not_keys():
    assert redact({"ab": ["cd", 1]}, clean_text=str.upper) == {"ab": ["CD", 1]}
