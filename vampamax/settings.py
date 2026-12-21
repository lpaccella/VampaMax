import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS


def _read_required_secret(variable):
    location = os.environ.get(variable)
    if not location:
        raise ImproperlyConfigured(f"{variable} must point to a secret file.")

    try:
        # Match the PostgreSQL image's trimming of trailing line feeds.
        value = Path(location).read_text(encoding="utf-8", newline="").rstrip("\n")
    except (OSError, UnicodeError, ValueError):
        raise ImproperlyConfigured(
            f"{variable} must point to a readable UTF-8 secret file."
        ) from None

    if not value.strip():
        raise ImproperlyConfigured(f"{variable} points to an empty secret file.")
    return value


BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = _read_required_secret("DJANGO_SECRET_KEY_FILE")
CREDENTIALS_MASTER_KEY_FILE = os.environ.get("CREDENTIALS_MASTER_KEY_FILE")
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]

DATABASES = {
    DEFAULT_DB_ALIAS: {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "vampamax"),
        "USER": os.environ.get("POSTGRES_USER", "vampamax"),
        "PASSWORD": _read_required_secret("POSTGRES_PASSWORD_FILE"),
        "HOST": os.environ.get("POSTGRES_HOST", "db"),
    }
}

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "accounts.apps.AccountsConfig",
    "companies.apps.CompaniesConfig",
    "inventory.apps.InventoryConfig",
    "content.apps.ContentConfig",
    "analysis.apps.AnalysisConfig",
    "inbox.apps.InboxConfig",
    "notifications.apps.NotificationsConfig",
    "jobs.apps.JobsConfig",
    "procrastinate.contrib.django",
]

PROCRASTINATE_DATABASE_ALIAS = DEFAULT_DB_ALIAS
PROCRASTINATE_IMPORT_PATHS = [
    "jobs.recovery", "inventory.tasks", "content.tasks", "content.recovery", "notifications.tasks",
]
TELEGRAM_REAL_ENABLED = os.environ.get("VAMPAMAX_TELEGRAM_REAL_ENABLED") == "1"
TELEGRAM_SENDER = os.environ.get("VAMPAMAX_TELEGRAM_SENDER") == "1"
TELEGRAM_TOKEN_FILE = os.environ.get("TELEGRAM_TOKEN_FILE") if TELEGRAM_SENDER else None
TELEGRAM_PRIVATE_ORIGIN = os.environ.get("VAMPAMAX_TELEGRAM_PRIVATE_ORIGIN", "")
TELEGRAM_ALLOWED_HOST = os.environ.get("VAMPAMAX_TELEGRAM_ALLOWED_HOST", "")
INVENTORY_REAL_ENABLED = os.environ.get("VAMPAMAX_INVENTORY_REAL_ENABLED") == "1"
INVENTORY_APPROVED_SCOPE = os.environ.get("VAMPAMAX_INVENTORY_APPROVED_SCOPE", "")
# Tests can inject a callable that takes a PageRequest and returns a PageResult.
INVENTORY_PAGE_READER = None

WORKER_HEARTBEAT_SECONDS = int(os.environ.get("VAMPAMAX_WORKER_HEARTBEAT_SECONDS", "10"))
WORKER_STALLED_SECONDS = int(os.environ.get("VAMPAMAX_WORKER_STALLED_SECONDS", "30"))
JOB_RECOVERY_INTERVAL_SECONDS = int(
    os.environ.get("VAMPAMAX_JOB_RECOVERY_INTERVAL_SECONDS", "60")
)
MONITOR_TICK_INTERVAL_SECONDS = int(
    os.environ.get("VAMPAMAX_MONITOR_TICK_INTERVAL_SECONDS", JOB_RECOVERY_INTERVAL_SECONDS)
)
MONITOR_TICK_BATCH_SIZE = int(os.environ.get("VAMPAMAX_MONITOR_TICK_BATCH_SIZE", "50"))
if not 0 < WORKER_HEARTBEAT_SECONDS < WORKER_STALLED_SECONDS:
    raise ImproperlyConfigured(
        "The worker heartbeat interval must be positive and below its timeout."
    )
if JOB_RECOVERY_INTERVAL_SECONDS <= 0 or 60 % JOB_RECOVERY_INTERVAL_SECONDS:
    raise ImproperlyConfigured(
        "VAMPAMAX_JOB_RECOVERY_INTERVAL_SECONDS must be a positive divisor of 60."
    )
if MONITOR_TICK_INTERVAL_SECONDS <= 0 or 60 % MONITOR_TICK_INTERVAL_SECONDS:
    raise ImproperlyConfigured(
        "VAMPAMAX_MONITOR_TICK_INTERVAL_SECONDS must be a positive divisor of 60."
    )
if MONITOR_TICK_BATCH_SIZE <= 0:
    raise ImproperlyConfigured("VAMPAMAX_MONITOR_TICK_BATCH_SIZE must be positive.")

PROCRASTINATE_WORKER_DEFAULTS = {
    "update_heartbeat_interval": WORKER_HEARTBEAT_SECONDS,
    "stalled_worker_timeout": WORKER_STALLED_SECONDS,
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "vampamax.urls"
WSGI_APPLICATION = "vampamax.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
            ],
        },
    },
]

TIME_ZONE = "UTC"
USE_TZ = True
STATIC_URL = "static/"
