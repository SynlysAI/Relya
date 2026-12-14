"""Celery entry point used by the worker and scheduler."""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "relya.settings")
app = Celery("relya")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
