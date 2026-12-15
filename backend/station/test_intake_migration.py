import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from .models import Job, Outbox, Slot, Station
from .services import perform, tick


@pytest.mark.django_db(transaction=True)
def test_legacy_waiting_return_preserves_source_and_finishes_after_device_report():
    previous = ("station", "0004_slot_topology")
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    executor.migrate([previous])
    old = executor.loader.project_state([previous]).apps
    try:
        station = old.get_model("station", "Station").objects.create(slug="old", name="旧工站")
        jobs = old.get_model("station", "Job").objects
        slots = old.get_model("station", "Slot").objects
        lines = old.get_model("station", "JobLine").objects
        outbound = jobs.create(station=station, kind="outbound", status="completed", reference="O-1")
        returned = jobs.create(
            station=station, kind="return", status="awaiting_confirmation", reference="O-1",
        )
        storage = slots.create(
            station=station, kind="storage", code="S", zone="A", cabinet="A", reserved_by=returned,
        )
        buffer = slots.create(
            station=station, kind="buffer", code="B", zone="B", cabinet="B", reserved_by=returned,
            barcode="LEGACY",
        )
        source = lines.create(job=outbound, slot=storage, barcode="LEGACY", status="completed")
        line = lines.create(
            job=returned, slot=storage, buffer=buffer, barcode="LEGACY",
            status="awaiting_confirmation",
        )
        MigrationExecutor(connection).migrate(latest)

        job = Job.objects.get(pk=returned.pk)
        assert job.status == Job.Status.PENDING
        assert job.lines.get(pk=line.pk).source_line_id == source.pk
        assert Slot.objects.get(pk=buffer.pk).barcode == "LEGACY"
        assert Slot.objects.get(pk=storage.pk).barcode is None
        tick()
        tick()
        assert Slot.objects.get(pk=buffer.pk).barcode is None
        assert Slot.objects.get(pk=storage.pk).barcode == "LEGACY"
        assert not Outbox.objects.exists()
        current = Station.objects.get(pk=station.pk)
        result = perform(current, None, "return.confirm", {"job_id": returned.pk})
        assert result["job"]["status"] == "completed"
        assert Outbox.objects.get().payload["source_line_id"] == str(source.pk)
    finally:
        MigrationExecutor(connection).migrate(latest)
