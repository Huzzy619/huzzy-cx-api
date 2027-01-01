"""Date ranges in the words people use ("this week"), in the user's time zone."""

from datetime import date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from django.utils import timezone
from pydantic import BaseModel, Field


class Period(StrEnum):
    TODAY = "today"
    YESTERDAY = "yesterday"
    THIS_WEEK = "this_week"
    LAST_WEEK = "last_week"
    LAST_7_DAYS = "last_7_days"
    THIS_MONTH = "this_month"
    LAST_MONTH = "last_month"
    LAST_30_DAYS = "last_30_days"


class PeriodArgs(BaseModel):
    period: Period = Field(
        Period.LAST_7_DAYS,
        description="The range in words. Weeks start on Monday.",
    )
    start_date: date | None = Field(
        None, description="First day of a custom range; overrides period."
    )
    end_date: date | None = Field(
        None, description="Last day of a custom range (inclusive)."
    )


def resolve(args: PeriodArgs, zone: str) -> tuple[datetime, datetime]:
    """The range as aware datetimes: start inclusive, end exclusive."""

    tz = ZoneInfo(zone or "UTC")
    now = timezone.now().astimezone(tz)
    today = now.date()

    def midnight(day: date) -> datetime:
        return datetime.combine(day, time.min, tzinfo=tz)

    if args.start_date:
        end_day = args.end_date or today
        return midnight(args.start_date), midnight(end_day + timedelta(days=1))

    monday = today - timedelta(days=today.weekday())
    first_of_month = today.replace(day=1)

    match args.period:
        case Period.TODAY:
            return midnight(today), now
        case Period.YESTERDAY:
            return midnight(today - timedelta(days=1)), midnight(today)
        case Period.THIS_WEEK:
            return midnight(monday), now
        case Period.LAST_WEEK:
            return midnight(monday - timedelta(days=7)), midnight(monday)
        case Period.THIS_MONTH:
            return midnight(first_of_month), now
        case Period.LAST_MONTH:
            previous = (first_of_month - timedelta(days=1)).replace(day=1)
            return midnight(previous), midnight(first_of_month)
        case Period.LAST_30_DAYS:
            return now - timedelta(days=30), now
        case _:
            return now - timedelta(days=7), now


def describe(frm: datetime, to: datetime) -> dict[str, str]:
    return {"from": frm.isoformat(), "to": to.isoformat()}
