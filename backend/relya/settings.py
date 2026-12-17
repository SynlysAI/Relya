"""Runtime settings for the station console and simulator."""

import os
from pathlib import Path
from urllib.parse import urlsplit

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
# 发布版本：OpenAPI 与健康检查对外报告同一口径，随 pyproject / package.json 同步更新。
RELYA_VERSION = "0.7.0"


def env_list(name, default=""):
    """Parse a comma-separated list without empty members."""
    return [part.strip() for part in os.environ.get(name, default).split(",") if part.strip()]


DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
RELYA_AUTH_MODE = os.environ.get("RELYA_AUTH_MODE", "local").strip()
PLANE_AUTH_BASE_URL = os.environ.get("PLANE_AUTH_BASE_URL", "").strip().rstrip("/")
PLANE_DEPLOYMENT_ID = os.environ.get("PLANE_DEPLOYMENT_ID", "").strip()
if RELYA_AUTH_MODE not in {"local", "plane"}:
    raise ImproperlyConfigured("RELYA_AUTH_MODE must be local or plane.")
if RELYA_AUTH_MODE == "plane":
    try:
        plane_url = urlsplit(PLANE_AUTH_BASE_URL)
        plane_port = plane_url.port
    except ValueError:
        raise ImproperlyConfigured("PLANE_AUTH_BASE_URL must be a valid origin.") from None
    development_origin = DEBUG and plane_url.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not plane_url.hostname
        or plane_port == 0
        or plane_url.username is not None
        or plane_url.path
        or plane_url.query
        or plane_url.fragment
        or any(character.isspace() for character in PLANE_AUTH_BASE_URL)
        or (plane_url.scheme != "https" and not (development_origin and plane_url.scheme == "http"))
    ):
        raise ImproperlyConfigured("PLANE_AUTH_BASE_URL must be an HTTPS origin.")
    if not PLANE_DEPLOYMENT_ID or len(PLANE_DEPLOYMENT_ID) > 100:
        raise ImproperlyConfigured("PLANE_DEPLOYMENT_ID must have 1 to 100 characters.")
# plane-material.v1 投递端：独立演示使用模拟接收端，正式环境使用站端集成凭据。
RELYA_MATERIAL_SINK = os.environ.get("RELYA_MATERIAL_SINK", "simulated").strip()
PLANE_MATERIAL_BASE_URL = os.environ.get("PLANE_MATERIAL_BASE_URL", "").strip().rstrip("/")
PLANE_MATERIAL_WORKSPACE = os.environ.get("PLANE_MATERIAL_WORKSPACE", "").strip()
PLANE_MATERIAL_TOKEN = os.environ.get("PLANE_MATERIAL_TOKEN", "").strip()
if RELYA_MATERIAL_SINK not in {"simulated", "plane"}:
    raise ImproperlyConfigured("RELYA_MATERIAL_SINK must be simulated or plane.")
if RELYA_MATERIAL_SINK == "plane":
    material_url = urlsplit(PLANE_MATERIAL_BASE_URL)
    if (
        material_url.scheme not in {"https"} | ({"http"} if DEBUG else set())
        or not material_url.netloc
        or material_url.path not in {"", "/"}
        or material_url.query
        or material_url.fragment
    ):
        raise ImproperlyConfigured("PLANE_MATERIAL_BASE_URL must be an HTTPS origin.")
    if not PLANE_MATERIAL_WORKSPACE or len(PLANE_MATERIAL_WORKSPACE) > 128:
        raise ImproperlyConfigured("PLANE_MATERIAL_WORKSPACE must have 1 to 128 characters.")
    if not PLANE_MATERIAL_TOKEN or len(PLANE_MATERIAL_TOKEN) > 512:
        raise ImproperlyConfigured("PLANE_MATERIAL_TOKEN must have 1 to 512 characters.")
_secret = os.environ.get("DJANGO_SECRET_KEY")
if not _secret and os.environ.get("DATABASE_URL"):
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY when configuring a database.")
SECRET_KEY = _secret or "development-only-local-sqlite-key"
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = os.environ.get("DJANGO_SECURE_COOKIES") == "1"
SECURE_HSTS_SECONDS = 31536000 if SESSION_COOKIE_SECURE else 0
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
if os.environ.get("DJANGO_BEHIND_PROXY") == "1":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "station",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "relya.urls"
WSGI_APPLICATION = "relya.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
DATABASES = {"default": dj_database_url.config(default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}")}
DATA_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "UTC"
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "station.authentication.PlaneSessionBackend",
]
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["station.authentication.WorkbenchSessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
}
SPECTACULAR_SETTINGS = {
    "TITLE": "Relya Station API",
    "DESCRIPTION": "Relya station console and simulator API.",
    "VERSION": RELYA_VERSION,
    "SERVE_INCLUDE_SCHEMA": False,
}
CELERY_BROKER_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
CELERY_TASK_IGNORE_RESULT = True
CELERY_BEAT_SCHEDULE = {
    "station-simulator-tick": {"task": "station.tick", "schedule": 2.0, "options": {"expires": 2}},
    "station-sync-intents": {"task": "station.sync_intents", "schedule": 30.0},
}
