"""Shared Celery tasks for simulator progression and event delivery."""

from celery import shared_task

from .services import sync_all_intents, tick


@shared_task(name="station.tick")
def station_tick():
    """Process due station work from durable database records."""
    tick()


@shared_task(name="station.sync_intents")
def station_sync_intents():
    """Pull issued station withdrawals from Plane when the material sink is live."""
    sync_all_intents()
