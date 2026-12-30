"""Production settings.

Secrets are supplied by the platform secret manager through environment
variables. ``DJANGO_SECRET_KEY`` has no usable default here so a misconfigured
deployment fails fast rather than running with the development key.
"""

from apps.common.secret_checks import require_strong_secret

from .base import *  # noqa: F403
from .base import env

DEBUG = False

SECRET_KEY = env("DJANGO_SECRET_KEY")

ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS")

# The base defaults point at localhost. In production every backing service must
# be named explicitly, so a missing variable fails at startup instead of silently
# connecting to the wrong place.
for _required in ("DATABASE_URL", "REDIS_URL", "CELERY_BROKER_URL"):
    env.str(_required)

# Security hardening. TLS is terminated at the ingress/load balancer.
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=True)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True

# Each of these lets its holder act as someone else: a signed-in user, a worker,
# or the server that signs in AI apps.
require_strong_secret("DJANGO_SECRET_KEY", str(SECRET_KEY))
if AUTH_JWT_ALGORITHM.startswith("HS"):  # noqa: F405
    require_strong_secret("AUTH_JWT_SECRET", AUTH_JWT_SECRET)  # noqa: F405
require_strong_secret("VOICE_WORKER_TOKEN", VOICE_WORKER_TOKEN)  # noqa: F405
require_strong_secret("TEMPORAL_WORKER_TOKEN", TEMPORAL_WORKER_TOKEN)  # noqa: F405
# Left blank, no AI app can sign in, so these are only checked when set.
for _name, _value in {
    "MCP_CLIENT_SECRET": MCP_CLIENT_SECRET,  # noqa: F405
    "MCP_SIGNING_KEY": MCP_SIGNING_KEY,  # noqa: F405
    "MCP_STORAGE_KEY": MCP_STORAGE_KEY,  # noqa: F405
}.items():
    if _value:
        require_strong_secret(_name, _value)
