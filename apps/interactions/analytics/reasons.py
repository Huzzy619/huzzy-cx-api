"""Escalation-reason taxonomy (FLEET-21): free-text handoff reasons to keys.

Rule-based for now; post-call enrichment can later store an LLM-chosen key in
Interaction.metadata["escalation_reason_key"], which always wins over these rules.
"""

import re

REASONS: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "asked_for_person",
        "Asked for a person",
        re.compile(
            r"\b(person|human|agent|someone|representative|speak to|talk to)\b", re.I
        ),
    ),
    (
        "over_ai_limit",
        "Over the AI's limit",
        re.compile(r"\b(limit|threshold|over|above|exceed)", re.I),
    ),
    (
        "idv_failed",
        "Identity check failed",
        re.compile(r"\b(id&v|idv|verif|identity|otp)", re.I),
    ),
    (
        "tool_failed",
        "A tool failed",
        re.compile(r"\b(tool|lookup|api|timeout|error|unavailable)\b", re.I),
    ),
    (
        "policy_requires_human",
        "Policy needs a person",
        re.compile(r"\b(policy|compliance|regulat|approval)", re.I),
    ),
    (
        "complaint",
        "Complaint",
        re.compile(r"\b(complain|angry|upset|frustrat|escalat)", re.I),
    ),
    (
        "not_understood",
        "Not understood",
        re.compile(r"\b(understand|unclear|repeat|confus|didn'?t get)", re.I),
    ),
    (
        "out_of_scope",
        "Out of scope",
        re.compile(r"\b(scope|not supported|cannot help|can't help|unsupported)", re.I),
    ),
    (
        "technical_issue",
        "Technical issue",
        re.compile(r"\b(audio|line|connection|noise|dropped|technical)\b", re.I),
    ),
]
LABELS = {key: label for key, label, _ in REASONS} | {"other": "Other"}


def classify_reason(text: str | None) -> str | None:
    if not text or not text.strip():
        return None

    words = text.replace("_", " ")
    for key, _label, pattern in REASONS:
        if pattern.search(words):
            return key

    return "other"
