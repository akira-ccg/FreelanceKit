import os
from pathlib import Path

from .settings import *

DEBUG = False

public_domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN")
if public_domain:
    ALLOWED_HOSTS = [*ALLOWED_HOSTS, public_domain]
    CSRF_TRUSTED_ORIGINS = [f"https://{public_domain}"]

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

STATIC_ROOT = Path("/tmp/freelancekit-static")
MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE.insert(
    MIDDLEWARE.index("django.middleware.security.SecurityMiddleware") + 1,
    "whitenoise.middleware.WhiteNoiseMiddleware",
)