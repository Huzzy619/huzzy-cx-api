"""Local development settings."""

from .base import *  # noqa: F403

DEBUG = True
API_DOCS_ENABLED = True

ALLOWED_HOSTS = ["*"]

# Log outgoing email to the console during development.
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# The Next.js console calls the API directly from the browser.
CORS_ALLOWED_ORIGINS = env_list(  # noqa: F405
    "CORS_ALLOWED_ORIGINS",
    default=["http://localhost:3000", "http://127.0.0.1:3000"],
)

# Cypress and seeds use realistic Nigerian numbers that may belong to real people:
# only numbers in PHONE_SANDBOX_ALLOWLIST get real SMS/WhatsApp here.
PHONE_SANDBOX = env.bool("PHONE_SANDBOX", default=True)  # noqa: F405

# Only development builds of the app receive pushes from a local API (MOB-PUSH-07).
PUSH_APP_ENVIRONMENT = env.str("PUSH_APP_ENVIRONMENT", default="development")  # noqa: F405

# Local runs and e2e suites submit the contact form many times an hour.
PUBLIC_LEAD_RATE_LIMIT = env.int("PUBLIC_LEAD_RATE_LIMIT", default=500)  # noqa: F405

# The same suites sign up a new business for almost every test.
AUTH_SIGNUP_ATTEMPT_LIMIT = env.int("AUTH_SIGNUP_ATTEMPT_LIMIT", default=5000)  # noqa: F405
AUTH_LOGIN_IP_LIMIT = env.int("AUTH_LOGIN_IP_LIMIT", default=5000)  # noqa: F405
