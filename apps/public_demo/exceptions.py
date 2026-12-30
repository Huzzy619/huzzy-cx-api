"""Why a visitor can't start a call. The home page words each code itself."""

from apps.common.exceptions import RateLimitedError, ServiceUnavailableError


class DemoUnavailableError(ServiceUnavailableError):
    code = "demo_unavailable"


class VisitorLimitError(RateLimitedError):
    code = "demo_visitor_limit"


class DailyLimitError(RateLimitedError):
    code = "demo_daily_limit"


class AllLinesBusyError(RateLimitedError):
    code = "demo_busy"
