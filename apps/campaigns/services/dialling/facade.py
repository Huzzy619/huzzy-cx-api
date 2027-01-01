"""Campaign dialler facade.

Public API is re-exported from focused modules so existing
``from apps.campaigns.services import dialler`` call sites stay stable.
"""

from apps.campaigns.services.audience.contacts import (
    add_suppression,
    cancel_callback,
    create_callback_request,
    import_campaign_audience,
    lift_suppression,
    register_opt_out,
)
from apps.campaigns.services.dialling.common import _adapter_for_connection, _setting
from apps.campaigns.services.dialling.engine import (
    DriveDiallingService,
    DriveSummary,
    _in_contact_hours,
    drive_dialling,
    reconcile_dial_for_interaction,
)
from apps.campaigns.services.dialling.lifecycle import (
    approve_campaign,
    cancel_campaign,
    complete_campaign,
    create_campaign,
    pause_campaign,
    preview_campaign,
    resume_campaign,
    schedule_campaign,
    start_campaign,
)
from apps.campaigns.services.dialling.metrics import (
    campaign_metric,
    refresh_campaign_metrics,
)
from apps.common.phone import normalise_phone

__all__ = [
    "DriveDiallingService",
    "DriveSummary",
    "_adapter_for_connection",
    "_in_contact_hours",
    "_setting",
    "add_suppression",
    "approve_campaign",
    "campaign_metric",
    "cancel_callback",
    "cancel_campaign",
    "complete_campaign",
    "create_callback_request",
    "create_campaign",
    "drive_dialling",
    "import_campaign_audience",
    "lift_suppression",
    "normalise_phone",
    "pause_campaign",
    "preview_campaign",
    "reconcile_dial_for_interaction",
    "refresh_campaign_metrics",
    "register_opt_out",
    "resume_campaign",
    "schedule_campaign",
    "start_campaign",
]
