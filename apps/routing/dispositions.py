"""Wrap-up outcomes (INT-71): one catalogue until tenants can edit their own."""

DISPOSITIONS = [
    {"code": "resolved", "label": "Resolved", "counts_as_resolved": True},
    {"code": "follow_up", "label": "Needs follow-up", "counts_as_resolved": False},
    {"code": "escalated", "label": "Escalated further", "counts_as_resolved": False},
    {"code": "callback", "label": "Callback scheduled", "counts_as_resolved": False},
    {"code": "no_action", "label": "No action needed", "counts_as_resolved": True},
    {"code": "wrong_number", "label": "Wrong number", "counts_as_resolved": False},
]
