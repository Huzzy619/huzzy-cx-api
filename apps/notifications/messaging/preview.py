"""Fixture context for every template, used by the preview view and tests."""

from typing import Any

from apps.notifications.messaging.context import frontend_url

_SIGN_IN = {
    "occurred_at": "14 Nov 2026, 09:41 WAT",
    "ip_address": "102.89.34.12",
    "user_agent": "Chrome 131 on macOS",
}
_ORG = {"organisation_name": "Northstar Financial"}

EMAIL_FIXTURES: dict[str, dict[str, Any]] = {
    "auth/verify_email": {
        "subject": "Verify your email for Kora CX",
        "context": {
            "first_name": "Ada",
            "email": "ada@northstar.ng",
            "code": "482913",
            "expires_minutes": 10,
            "verify_url": frontend_url("verify-email?email=ada%40northstar.ng"),
        },
    },
    "auth/login_otp": {
        "subject": "Your Kora CX sign-in code",
        "context": {
            "first_name": "Ada",
            "code": "730154",
            "expires_minutes": 10,
            **_SIGN_IN,
        },
    },
    "auth/mfa_setup_code": {
        "subject": "Confirm your Kora CX sign-in method",
        "context": {
            "first_name": "Ada",
            "code": "590274",
            "expires_minutes": 10,
            "method_label": "Email code",
        },
    },
    "auth/password_reset": {
        "subject": "Reset your Kora CX password",
        "context": {
            "first_name": "Ada",
            "email": "ada@northstar.ng",
            "code": "118402",
            "expires_minutes": 30,
            "reset_url": frontend_url("reset-password?token=preview-token"),
        },
    },
    "auth/password_changed": {
        "subject": "Your Kora CX password was changed",
        "context": {
            "first_name": "Ada",
            "email": "ada@northstar.ng",
            "reset_url": frontend_url("forgot-password"),
            **_SIGN_IN,
        },
    },
    "auth/new_login_alert": {
        "subject": "New sign-in to Kora CX",
        "context": {"first_name": "Ada", **_ORG, **_SIGN_IN},
    },
    "auth/mfa_enabled": {
        "subject": "Two-factor authentication is on",
        "context": {
            "first_name": "Ada",
            "method_label": "Authenticator app",
            "occurred_at": _SIGN_IN["occurred_at"],
        },
    },
    "auth/mfa_disabled": {
        "subject": "A two-factor method was removed",
        "context": {
            "first_name": "Ada",
            "method_label": "SMS code",
            "has_other_methods": False,
            "occurred_at": _SIGN_IN["occurred_at"],
        },
    },
    "auth/passkey_added": {
        "subject": "A passkey was added to your Kora CX account",
        "context": {
            "first_name": "Ada",
            "passkey_name": "MacBook Touch ID",
            **_SIGN_IN,
        },
    },
    "team/invitation": {
        "subject": "Bola invited you to Northstar Financial on Kora CX",
        "context": {
            "first_name": "Tunde",
            "inviter_name": "Bola Adeyemi",
            "role_label": "Supervisor",
            "expires_on": "21 Nov 2026",
            "accept_url": frontend_url("accept-invite?token=preview-token"),
            **_ORG,
        },
    },
    "team/invitation_reminder": {
        "subject": "Your invitation to Northstar Financial is waiting",
        "context": {
            "first_name": "Tunde",
            "inviter_name": "Bola Adeyemi",
            "role_label": "Supervisor",
            "expires_on": "21 Nov 2026",
            "accept_url": frontend_url("accept-invite?token=preview-token"),
            **_ORG,
        },
    },
    "billing/payment_success": {
        "subject": "Payment received: NGN 250,000.00",
        "context": {
            "first_name": "Ada",
            "amount": "NGN 250,000.00",
            "description": "Credit top-up",
            "reference": "KORA-TOPUP-8F2A1C",
            "paid_at": "14 Nov 2026",
            "payment_method": "Visa ending 4081",
            "billing_url": frontend_url("app/settings/billing"),
            **_ORG,
        },
    },
    "billing/payment_failed": {
        "subject": "Your Kora CX payment didn't go through",
        "context": {
            "first_name": "Ada",
            "amount": "NGN 250,000.00",
            "reference": "KORA-TOPUP-8F2A1C",
            "reason": "Insufficient funds",
            "retry_url": frontend_url("app/settings/billing"),
            **_ORG,
        },
    },
    "billing/invoice_ready": {
        "subject": "Invoice KORA-2026-0112 is ready",
        "context": {
            "first_name": "Ada",
            "invoice_number": "KORA-2026-0112",
            "amount": "NGN 480,000.00",
            "due_date": "28 Nov 2026",
            "pay_url": "https://checkout.paystack.com/preview",
            **_ORG,
        },
    },
    "billing/credits_topped_up": {
        "subject": "250,000 credits added to Northstar Financial",
        "context": {
            "first_name": "Ada",
            "credits_added": "250,000",
            "balance": "312,450",
            "reference": "KORA-TOPUP-8F2A1C",
            "billing_url": frontend_url("app/settings/billing"),
            **_ORG,
        },
    },
    "billing/low_balance": {
        "subject": "Northstar Financial is running low on credits",
        "context": {
            "first_name": "Ada",
            "balance": "4,200",
            "threshold": "10,000",
            "top_up_url": frontend_url("app/settings/billing"),
            **_ORG,
        },
    },
    "billing/ai_messaging_allowance": {
        "subject": "You've used 80% of this month's AI messaging",
        "context": {
            "first_name": "Ada",
            "percent": 80,
            "used_up": False,
            "used": "12,000",
            "included": "15,000",
            "billing_url": frontend_url("app/settings/billing"),
            **_ORG,
        },
    },
    "billing/invoice_unpaid_reminder": {
        "subject": "Reminder: invoice KORA-2026-0112 is unpaid",
        "context": {
            "first_name": "Ada",
            "invoice_number": "KORA-2026-0112",
            "amount": "NGN 480,000.00",
            "issued_on": "7 Nov 2026",
            "days_open": 7,
            "pay_url": "https://checkout.paystack.com/preview",
            **_ORG,
        },
    },
    "reminders/mfa_setup_nudge": {
        "subject": "Add a second step to sign in to Kora CX",
        "context": {"first_name": "Ada", "setup_url": frontend_url("setup-mfa")},
    },
    "alerts/alert": {
        "subject": "Queue General is overflowing",
        "context": {
            "first_name": "Ada",
            "title": "Queue General is overflowing",
            "body": "12 callers are waiting longer than 60 seconds.",
            "severity": "urgent",
            "action_url": frontend_url("app"),
        },
    },
    "leads/sales_notification": {
        "subject": "Book a demo: Ada Obi",
        "context": {
            "source_label": "Book a demo",
            "name": "Ada Obi",
            "email": "ada@example.com",
            "company": "Lagos Lending",
            "role": "Head of support",
            "team_size": "11-50",
            "phone": "+234 801 234 5678",
            "message": "We take 2,000 calls a day and want AI on the first line.",
            "received_at": "28 Nov 2026, 14:05",
        },
    },
    "leads/confirmation": {
        "subject": "We got your message — Kora CX",
        "context": {
            "first_name": "Ada",
            "source_noun": "demo request",
        },
    },
}

SMS_FIXTURES: dict[str, dict[str, Any]] = {
    "login_otp": {"code": "730154", "expires_minutes": 10},
    "mfa_setup_otp": {"code": "590274", "expires_minutes": 10},
    "password_reset_otp": {"code": "118402", "expires_minutes": 30},
}
