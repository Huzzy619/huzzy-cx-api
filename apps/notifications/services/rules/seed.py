"""Default rules are explicit. Organisation creation does not install them."""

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

    seed_hra_approval_rules(organisation)
    return rule


def seed_hra_approval_rules(organisation) -> list[NotificationRule]:
    """Notify supervisor and finance when a high-risk action needs a decision."""

    rows: list[NotificationRule] = []
    for role in ("supervisor", "finance"):
        existing = (
            NotificationRule.objects.filter(
                organisation=organisation,
                event_type="high_risk_action.pending_approval",
            )
            .order_by("created_at")
            .all()
        )

        match = next(
            (rule for rule in existing if (rule.recipient or {}).get("role") == role),
            None,
        )
        if match is not None:
            rows.append(match)
            continue

        rows.append(
            NotificationRule.objects.create(
                organisation=organisation,
                event_type="high_risk_action.pending_approval",
                severity=NotificationRule.Severity.HIGH,
                channels=["email"],
                recipient={"kind": "role", "role": role},
                debounce_key=f"hra-pending:{{aggregate_id}}:{role}",
                debounce_seconds=30,
                cascade_if_offline=True,
                title_template="High-risk action needs approval",
                body_template=(
                    f"Action {{aggregate_id}} is waiting for a {role} decision. "
                    "Open Approvals in the console to review."
                ),
                is_active=True,
            )
        )

    return rows
