"""Shared Celery tasks for simulator progression and event delivery."""

from celery import shared_task

from .services import tick


@shared_task(name="station.tick")
def station_tick():
    """Process due station work from durable database records."""
    tick()
