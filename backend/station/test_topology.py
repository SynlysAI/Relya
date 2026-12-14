import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from station.models import Slot
from station.services import seed_demo


@pytest.mark.django_db(transaction=True)
def test_legacy_topology_migration_preserves_slot_identity_and_history():
    previous = ("station", "0003_plane_identity")
    current = ("station", "0004_slot_topology")
    executor = MigrationExecutor(connection)
    executor.migrate([previous])
    old = executor.loader.project_state([previous]).apps
    try:
        station = old.get_model("station", "Station").objects.create(slug="demo", name="原演示站")
        slots = old.get_model("station", "Slot").objects
        job = old.get_model("station", "Job").objects.create(station=station, kind="outbound")
        slot = slots.create(
            station=station, kind="storage", code="A-01", zone="A", cabinet="A",
            barcode="MAT-LEGACY", enabled=False, reserved_by=job,
        )
        history = old.get_model("station", "JobLine").objects.create(
            job=job, slot=slot, barcode=slot.barcode,
        )
        other = slots.create(station=station, kind="storage", code="A-02", zone="A", cabinet="改造柜")
        buffer = slots.create(station=station, kind="buffer", code="BUFFER-01", zone="B", cabinet="B")

        MigrationExecutor(connection).migrate([current])
        migrated = Slot.objects.get(pk=slot.pk)
        assert (migrated.device_id, migrated.column, migrated.row) == ("DEMO-01", 1, 1)
        assert migrated.barcode == "MAT-LEGACY" and not migrated.enabled
        assert migrated.reserved_by_id == job.pk
        assert migrated.job_lines.get().pk == history.pk
        assert Slot.objects.get(pk=other.pk).column is None
        assert Slot.objects.get(pk=buffer.pk).column is None
        assert seed_demo().pk == station.pk
        assert Slot.objects.filter(station_id=station.pk).count() == 3
    finally:
        MigrationExecutor(connection).migrate([current])


@pytest.mark.django_db
def test_topology_rejects_duplicate_partial_and_out_of_bounds_coordinates():
    station = seed_demo()
    slot = station.slots.get(code="A-01")
    for changes in [
        {"row": 2}, {"display_row": 2}, {"row": 0}, {"column": 11},
        {"column": 9, "row": 5}, {"row": None}, {"display_row": None},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            station.slots.filter(pk=slot.pk).update(**changes)
    assert station.slots.filter(pk=slot.pk).update(device_id="CUSTOM-02", row=15) == 1
