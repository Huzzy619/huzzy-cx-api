"""Local development settings."""

from .base import *  # noqa: F403

DEBUG = True

ALLOWED_HOSTS = ["*"]

# Log outgoing email to the console during development.
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# The Next.js console calls the API directly from the browser.
CORS_ALLOWED_ORIGINS = env_list(  # noqa: F405
    "CORS_ALLOWED_ORIGINS",
    default=["http://localhost:3000", "http://127.0.0.1:3000"],
)

# Local runs and e2e suites submit the contact form many times an hour.
PUBLIC_LEAD_RATE_LIMIT = env.int("PUBLIC_LEAD_RATE_LIMIT", default=500)  # noqa: F405
