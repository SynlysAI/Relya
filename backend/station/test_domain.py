from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from .models import DeliveryReceipt, Intent, Outbox, Slot, Station
from .services import DomainError, perform, seed_demo, station_state, tick


class StationDomainTests(TestCase):
    """验证物理占用、审核和事实投递。"""

    def setUp(self):
        self.station = Station.objects.create(slug="test", name="测试工站")
        self.storage = Slot.objects.create(
            station=self.station, code="A1", zone="A", cabinet="A", kind="storage"
        )
        self.buffer = Slot.objects.create(
            station=self.station, code="B1", zone="B", cabinet="B", kind="buffer"
        )

    def act(self, action, **payload):
        """执行当前测试工站的操作。"""
        return perform(self.station, None, action, payload)

    def inbound(self, barcode="BOX-001"):
        """完成一件通用物料的模拟入站。"""
        job = self.act(
            "inbound.start",
            barcode=barcode,
            slot_id=str(self.storage.pk),
            buffer_id=str(self.buffer.pk),
        )["job"]
        tick()
        return self.act("inbound.confirm", job_id=job["id"])["job"]

    def test_confirmed_inbound_never_creates_ledger_inbound(self):
        self.assertEqual(self.inbound()["status"], "completed")
        state = station_state(self.station)
        self.assertEqual(state["slots"][0]["barcode"], "BOX-001")
        self.assertFalse(state["outbox"])

    def test_cancelling_handoff_preserves_physical_occupancy(self):
        self.inbound()
        Intent.objects.create(station=self.station, reference="ORDER-01", barcodes=["BOX-001"])
        job = self.act("outbound.start", reference="ORDER-01", barcodes=["BOX-001"])["job"]
        tick()
        self.act("job.cancel", job_id=job["id"])
        state = station_state(self.station)
        self.assertEqual(state["slots"][1]["barcode"], "BOX-001")
        self.assertFalse(state["outbox"])

    def test_denied_outbound_keeps_physical_material_untouched(self):
        self.inbound()
        Intent.objects.create(station=self.station, reference="ORDER-01", barcodes=["BOX-001"])
        self.act("simulator.configure", authorize=False)
        with self.assertRaises(DomainError):
            self.act("outbound.start", reference="ORDER-01", barcodes=["BOX-001"])
        self.assertEqual(station_state(self.station)["slots"][0]["barcode"], "BOX-001")

    def test_multi_item_outbound_moves_one_per_buffer_and_retries_same_fact(self):
        self.inbound()
        Slot.objects.create(
            station=self.station,
            code="A2",
            zone="A",
            cabinet="A",
            kind="storage",
            barcode="BOX-002",
        )
        Intent.objects.create(
            station=self.station, reference="ORDER-01", barcodes=["BOX-001", "BOX-002"]
        )
        job = self.act("outbound.start", reference="ORDER-01", barcodes=["BOX-001", "BOX-002"])[
            "job"
        ]
        first, second = job["lines"]
        tick()
        self.act("simulator.configure", sink_online=False)
        with self.assertRaises(DomainError):
            self.act("outbound.confirm", job_id=job["id"], line_id=second["id"])
        job = self.act("outbound.confirm", job_id=job["id"], line_id=first["id"])["job"]
        self.assertEqual(job["status"], "pending")
        tick()
        event = self.station.outbox.get()
        self.assertEqual(event.status, Outbox.Status.RETRY)
        self.assertEqual(event.attempts, 1)
        self.act("simulator.configure", sink_online=True)
        self.act("outbox.retry", event_id=str(event.pk))
        job = self.act("outbound.confirm", job_id=job["id"], line_id=second["id"])["job"]
        self.assertEqual(job["status"], "completed")
        tick()
        event.refresh_from_db()
        self.assertEqual(event.status, Outbox.Status.DELIVERED)
        self.assertEqual(event.attempts, 2)
        self.assertEqual(self.station.outbox.filter(kind=Outbox.Kind.OUT).count(), 2)
        first_receipt = event.delivered_at
        self.station.outbox.filter(pk=event.pk).update(status=Outbox.Status.PENDING)
        self.act("simulator.configure", sink_online=False)
        tick()
        event.refresh_from_db()
        self.assertEqual(event.delivered_at, first_receipt)
        self.assertEqual(DeliveryReceipt.objects.filter(event=event).count(), 1)

    def test_stocktake_captures_swaps_and_requires_review_before_commit(self):
        self.inbound()
        other = Slot.objects.create(
            station=self.station,
            code="A2",
            zone="A",
            cabinet="A",
            kind="storage",
            barcode="BOX-002",
        )
        job = self.act("stocktake.start", scope="all")["job"]
        self.act(
            "stocktake.observe", job_id=job["id"], slot_id=str(self.storage.pk), barcode="BOX-002"
        )
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(other.pk), barcode="BOX-001")
        with self.assertRaises(DomainError):
            self.act("stocktake.submit", job_id=job["id"])
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.buffer.pk), barcode=None)
        self.act("stocktake.submit", job_id=job["id"])
        self.storage.refresh_from_db()
        self.assertEqual(self.storage.barcode, "BOX-001")
        approved = self.act("stocktake.approve", job_id=job["id"])["job"]
        self.assertEqual(approved["status"], "completed")
        self.storage.refresh_from_db()
        self.assertEqual(self.storage.barcode, "BOX-002")
        self.assertEqual(
            self.station.outbox.get(kind=Outbox.Kind.SNAPSHOT).payload["barcodes"],
            ["BOX-001", "BOX-002"],
        )

    def test_soft_pause_allows_pickup_and_defers_the_next_dispatch(self):
        station = seed_demo()

        def act(action, **payload):
            return perform(station, None, action, payload)

        job = act("outbound.start", reference="OUT-1001", barcodes=["MAT-0001", "MAT-0002"])["job"]
        first, second = job["lines"]
        tick()
        act("control", command="pause")
        with self.assertRaises(DomainError) as stopped:
            act("outbound.start", reference="OUT-1001", barcodes=["MAT-0002"])
        self.assertEqual(stopped.exception.code, "STATION_UNAVAILABLE")
        job = act("outbound.confirm", job_id=job["id"], line_id=first["id"])["job"]
        self.assertEqual(job["status"], "pending")
        with self.assertRaises(DomainError):
            act("outbound.confirm", job_id=job["id"], line_id=first["id"])
        tick()
        self.assertEqual(station.slots.get(barcode="MAT-0002").kind, Slot.Kind.STORAGE)
        self.assertEqual(station.outbox.filter(kind=Outbox.Kind.OUT).count(), 1)
        act("control", command="resume")
        tick()
        self.assertEqual(station.slots.get(barcode="MAT-0002").kind, Slot.Kind.BUFFER)
        job = act("outbound.confirm", job_id=job["id"], line_id=second["id"])["job"]
        self.assertEqual(job["status"], "completed")
        self.assertEqual(station.outbox.filter(kind=Outbox.Kind.OUT).count(), 2)

    def test_scheduled_zone_inventory_does_not_generate_full_snapshot(self):
        schedule = self.act("schedule.create", scope="A", interval_minutes=5)["schedule"]
        self.station.schedules.filter(pk=schedule["id"]).update(
            next_run_at=timezone.now() - timedelta(seconds=1)
        )
        tick()
        tick()
        job = self.station.jobs.get()
        self.assertEqual(job.scope, "A")
        self.act(
            "stocktake.observe", job_id=str(job.pk), slot_id=str(self.storage.pk), barcode="BOX-003"
        )
        self.act("stocktake.submit", job_id=str(job.pk))
        self.act("stocktake.approve", job_id=str(job.pk))
        self.assertEqual(self.station.outbox.get().kind, Outbox.Kind.ADJUST)

    def test_return_requires_prior_matching_outbound(self):
        self.inbound()
        Intent.objects.create(station=self.station, reference="ORDER-01", barcodes=["BOX-001"])
        job = self.act("outbound.start", reference="ORDER-01", barcodes=["BOX-001"])["job"]
        tick()
        self.act("outbound.confirm", job_id=job["id"], line_id=job["lines"][0]["id"])
        coordinates = {
            "barcode": "BOX-001",
            "slot_id": str(self.storage.pk),
            "buffer_id": str(self.buffer.pk),
        }
        with self.assertRaises(DomainError):
            self.act("return.start", reference="OTHER-ORDER", **coordinates)
        job = self.act("return.start", reference="ORDER-01", **coordinates)["job"]
        tick()
        self.act("return.confirm", job_id=job["id"])
        self.assertEqual(
            self.station.outbox.get(kind=Outbox.Kind.RETURN).payload["reference"], "ORDER-01"
        )
        count = self.act("stocktake.start", scope="A")["job"]
        self.act(
            "stocktake.observe", job_id=count["id"], slot_id=str(self.storage.pk), barcode=None
        )
        self.act("stocktake.submit", job_id=count["id"])
        self.act("stocktake.approve", job_id=count["id"])
        with self.assertRaises(DomainError):
            self.act("return.start", reference="ORDER-01", **coordinates)

    def test_interrupted_handoff_recovers_through_reviewed_observation(self):
        self.inbound()
        Intent.objects.create(station=self.station, reference="ORDER-01", barcodes=["BOX-001"])
        job = self.act("outbound.start", reference="ORDER-01", barcodes=["BOX-001"])["job"]
        tick()
        self.act("simulator.configure", online=False)
        state = station_state(self.station)
        self.assertEqual(state["slots"][1]["status"], "unknown")
        self.assertEqual(state["slots"][1]["barcode"], "BOX-001")
        self.assertFalse(state["outbox"])
        self.act("simulator.configure", online=True)
        with self.assertRaises(DomainError):
            self.act("outbound.confirm", job_id=job["id"], line_id=job["lines"][0]["id"])
        count = self.act("stocktake.start", scope="B")["job"]
        self.act(
            "stocktake.observe", job_id=count["id"], slot_id=str(self.buffer.pk), barcode="BOX-001"
        )
        self.act("stocktake.submit", job_id=count["id"])
        self.act("stocktake.approve", job_id=count["id"])
        self.assertEqual(station_state(self.station)["slots"][1]["status"], "occupied")

    def test_demo_topology_has_expected_capacity_and_seed_is_repeatable(self):
        station = seed_demo()
        slots = station_state(station)["slots"]
        storage = [slot for slot in slots if slot["kind"] == Slot.Kind.STORAGE]
        buffers = [slot for slot in slots if slot["kind"] == Slot.Kind.BUFFER]
        self.assertEqual(len(storage), 92)
        self.assertEqual(len(buffers), 2)
        self.assertEqual(
            {(slot["column"], slot["row"], slot["max_height_mm"]) for slot in storage},
            {
                (column, row, height)
                for columns, rows, height in [(range(1, 5), 14, 50), (range(5, 9), 7, 110),
                                               (range(9, 11), 4, 200)]
                for column in columns for row in range(1, rows + 1)
            },
        )
        self.assertTrue(all(slot["device_id"] and slot["display_coordinate"] for slot in storage))
        self.assertTrue(all(slot["column"] is None for slot in buffers))
        station.slots.filter(barcode="MAT-0001").update(barcode=None)
        self.assertEqual(seed_demo().pk, station.pk)
        self.assertFalse(station.slots.filter(barcode="MAT-0001").exists())
