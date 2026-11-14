"""Default rules are explicit. Organisation creation does not install them."""

from __future__ import annotations

from apps.notifications.models import NotificationRule


def seed_default_rules(organisation) -> NotificationRule:
    """One urgent supervisor rule for queue overflow."""

    rule, _created = NotificationRule.objects.get_or_create(
        organisation=organisation,
        event_type="interaction.overflow",
        defaults={
            "severity": NotificationRule.Severity.URGENT,
            "channels": ["sms", "email"],
            "recipient": {"kind": "role", "role": "supervisor"},
            "debounce_key": "overflow:{aggregate_id}",
            "debounce_seconds": 5,
            "cascade_if_offline": True,
            "title_template": "Queue overflow",
            "body_template": "Interaction {aggregate_id} overflowed.",
            "is_active": True,
        },
    )
    return rule
