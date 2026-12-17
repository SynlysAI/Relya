from datetime import timedelta
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from .models import (
    Alarm,
    DeliveryReceipt,
    Intent,
    Job,
    Observation,
    Outbox,
    Slot,
    Station,
    Todo,
)
from .services import DomainError, perform, records, seed_demo, station_state, tick, trace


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

    def dispatch(self, reference="ORDER-01", *barcodes):
        """创建出库作业并等待模拟设备把第一件搬到位。"""
        Intent.objects.create(
            station=self.station, reference=reference, barcodes=list(barcodes)
        )
        job = self.act("outbound.start", reference=reference, barcodes=list(barcodes))["job"]
        tick()
        return job

    def arrive(self):
        """等待模拟设备回报在途物料的到达。"""
        tick()

    def inbound(self, barcode="BOX-001"):
        """完成一件通用物料的模拟入站。"""
        self.act("simulator.buffer", buffer_id=self.buffer.pk, barcode=barcode)
        job = self.act(
            "inbound.start",
            barcode=barcode,
            slot_id=str(self.storage.pk),
            buffer_id=str(self.buffer.pk),
        )["job"]
        tick()
        tick()
        return self.act("inbound.confirm", job_id=job["id"])["job"]

    def test_confirmed_inbound_never_creates_ledger_inbound(self):
        self.assertEqual(self.inbound()["status"], "completed")
        state = station_state(self.station)
        self.assertEqual(state["slots"][0]["barcode"], "BOX-001")
        self.assertFalse(state["outbox"])

    def test_inbound_requires_buffer_observation_and_device_result_before_confirmation(self):
        coordinates = {"barcode": "BOX-001", "slot_id": self.storage.pk, "buffer_id": self.buffer.pk}
        with self.assertRaises(DomainError) as empty:
            self.act("inbound.start", **coordinates)
        self.assertEqual(empty.exception.code, "BUFFER_EMPTY")
        self.assertFalse(self.station.jobs.exists())
        self.act("simulator.buffer", buffer_id=self.buffer.pk, barcode="BOX-001")
        job = self.act("inbound.start", **coordinates)["job"]
        self.buffer.refresh_from_db()
        self.storage.refresh_from_db()
        self.assertEqual(self.buffer.barcode, "BOX-001")
        self.assertIsNone(self.storage.barcode)
        self.assertEqual(str(self.buffer.reserved_by_id), job["id"])
        self.assertEqual(self.buffer.reserved_by_id, self.storage.reserved_by_id)
        with self.assertRaises(DomainError):
            self.act("inbound.confirm", job_id=job["id"])
        self.act("control", command="pause")
        tick()
        self.assertEqual(self.station.jobs.get().status, "pending")
        self.act("control", command="resume")
        tick()
        tick()
        self.buffer.refresh_from_db()
        self.storage.refresh_from_db()
        self.assertIsNone(self.buffer.barcode)
        self.assertEqual(self.storage.barcode, "BOX-001")
        self.assertEqual(str(self.storage.reserved_by_id), job["id"])
        self.assertEqual(self.station.jobs.get().status, "awaiting_confirmation")
        self.act("control", command="pause")
        confirmed = self.act("inbound.confirm", job_id=job["id"])
        self.assertEqual(confirmed, self.act("inbound.confirm", job_id=job["id"]))
        self.assertFalse(self.station.slots.filter(reserved_by__isnull=False).exists())
        self.assertFalse(self.station.outbox.exists())

    def test_terminating_handoff_keeps_board_at_last_known_position(self):
        self.inbound()
        job = self.dispatch("ORDER-01", "BOX-001")
        tick()
        todo = self.station.todos.get(kind=Todo.Kind.PICKUP)
        self.assertEqual(str(todo.line_id), job["lines"][0]["id"])
        with self.assertRaises(DomainError) as cancel:
            self.act("job.cancel", job_id=job["id"])
        self.assertEqual(cancel.exception.code, "INVALID_STATE")
        terminated = self.act("outbound.terminate", job_id=job["id"], reason="领用取消")
        line = terminated["job"]["lines"][0]
        self.assertEqual(line["status"], "cancelled")
        self.assertEqual(line["last_known"], {"slot_id": str(self.buffer.pk), "code": "B1", "unknown": False})
        self.assertTrue(line["arrived_at"])
        todo.refresh_from_db()
        self.assertEqual((todo.status, todo.decision), ("done", "terminated"))
        self.assertFalse(self.station.todos.filter(status=Todo.Status.OPEN).exists())
        state = station_state(self.station)
        self.assertEqual(state["slots"][1]["barcode"], "BOX-001")
        self.assertFalse(state["outbox"])
        self.assertEqual(state["jobs"][0]["status"], "cancelled")
        self.assertTrue(
            self.station.audit.filter(action="outbound.terminate", detail__contains="领用取消").exists()
        )

    def test_dispatch_is_in_transit_until_device_reports_arrival(self):
        self.inbound()
        job = self.dispatch("ORDER-01", "BOX-001")
        line = station_state(self.station)["jobs"][0]["lines"][0]
        self.assertEqual(line["status"], "running")
        self.assertEqual(line["buffer_id"], str(self.buffer.pk))
        self.assertEqual(line["last_known"], {"slot_id": str(self.storage.pk), "code": "A1", "unknown": False})
        self.assertIsNone(line["arrived_at"])
        self.storage.refresh_from_db()
        self.assertEqual(self.storage.barcode, "BOX-001")
        self.assertEqual(self.station.jobs.get(kind="outbound").status, "running")
        self.assertFalse(self.station.todos.exists())
        with self.assertRaises(DomainError):
            self.act("outbound.confirm", job_id=job["id"], line_id=job["lines"][0]["id"])
        self.arrive()
        tick()
        tick()
        self.assertEqual(self.station.todos.filter(kind=Todo.Kind.PICKUP).count(), 1)
        line = station_state(self.station)["jobs"][0]["lines"][0]
        self.assertEqual(line["status"], "awaiting_confirmation")
        self.assertEqual(line["last_known"]["slot_id"], str(self.buffer.pk))
        self.assertTrue(line["arrived_at"])
        self.assertEqual(self.station.jobs.get(kind="outbound").status, "awaiting_confirmation")
        confirmed = self.act("outbound.confirm", job_id=job["id"], line_id=job["lines"][0]["id"])
        self.assertEqual(confirmed["job"]["lines"][0]["last_known"]["slot_id"], str(self.buffer.pk))
        todo = self.station.todos.get(kind=Todo.Kind.PICKUP)
        self.assertEqual((todo.status, todo.decision), ("done", "picked"))
        event = self.station.outbox.get(kind=Outbox.Kind.OUT)
        self.assertEqual(event.payload["line_id"], job["lines"][0]["id"])
        self.assertEqual(event.payload["job_id"], job["id"])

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
        tick()
        self.act("simulator.configure", sink_online=False)
        with self.assertRaises(DomainError):
            self.act("outbound.confirm", job_id=job["id"], line_id=second["id"])
        job = self.act("outbound.confirm", job_id=job["id"], line_id=first["id"])["job"]
        self.assertEqual(job["status"], "pending")
        tick()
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

    def test_soft_pause_registers_in_transit_result_and_defers_next_dispatch(self):
        station = seed_demo()

        def act(action, **payload):
            return perform(station, None, action, payload)

        job = act("outbound.start", reference="OUT-1001", barcodes=["MAT-0001", "MAT-0002"])["job"]
        first, second = job["lines"]
        tick()
        self.assertEqual(station.jobs.get().status, "running")
        act("control", command="pause")
        tick()
        self.assertEqual(station.slots.get(barcode="MAT-0001").kind, Slot.Kind.BUFFER)
        self.assertEqual(station.jobs.get().status, "awaiting_confirmation")
        self.assertEqual(station.todos.filter(kind=Todo.Kind.PICKUP, status=Todo.Status.OPEN).count(), 1)
        with self.assertRaises(DomainError) as stopped:
            act("outbound.start", reference="OUT-1001", barcodes=["MAT-0002"])
        self.assertEqual(stopped.exception.code, "STATION_UNAVAILABLE")
        job = act("outbound.confirm", job_id=job["id"], line_id=first["id"])["job"]
        self.assertEqual(job["status"], "pending")
        with self.assertRaises(DomainError):
            act("outbound.confirm", job_id=job["id"], line_id=first["id"])
        tick()
        self.assertEqual(station.jobs.get().status, "pending")
        self.assertEqual(station.slots.get(barcode="MAT-0002").kind, Slot.Kind.STORAGE)
        self.assertEqual(station.outbox.filter(kind=Outbox.Kind.OUT).count(), 1)
        act("control", command="resume")
        tick()
        self.assertEqual(station.slots.get(barcode="MAT-0002").kind, Slot.Kind.STORAGE)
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

    def due(self, schedule):
        """把计划标记为已到期。"""
        self.station.schedules.filter(pk=schedule["id"]).update(
            next_run_at=timezone.now() - timedelta(seconds=1)
        )

    def test_scheduled_count_records_started_result_and_links_the_job(self):
        """定时盘点到期启动后记录 started，并关联生成的作业。"""
        schedule = self.act("schedule.create", scope="all", interval_minutes=5)["schedule"]
        self.due(schedule)
        tick()
        state = station_state(self.station)
        row = state["schedules"][0]
        self.assertEqual(row["last_result"], "started")
        self.assertIsNotNone(row["last_attempt_at"])
        job = self.station.jobs.get()
        self.assertEqual(row["last_job_id"], str(job.pk))
        self.assertEqual(row["last_detail"], "")

    def test_scheduled_count_records_failure_when_its_scope_no_longer_exists(self):
        """盘点范围消失后记录一次失败、原因和下一次运行时间。"""
        schedule = self.act("schedule.create", scope="A", interval_minutes=5)["schedule"]
        self.due(schedule)
        self.storage.delete()
        tick()
        row = self.station.schedules.get(pk=schedule["id"])
        self.assertEqual(row.last_result, "failed")
        self.assertIn("没有库位", row.last_detail)
        self.assertIsNone(row.last_job_id)
        self.assertEqual(row.next_run_at, row.last_attempt_at + timedelta(minutes=5))
        self.assertTrue(self.station.alarms.filter(code="INVALID_SCOPE").exists())

    def test_schedule_job_remains_visible_after_the_history_window(self):
        """计划指向的旧盘点作业在最近 100 条历史之外仍可定位。"""
        job = self.station.jobs.create(kind=Job.Kind.STOCKTAKE, status=Job.Status.COMPLETED)
        self.station.schedules.create(
            scope="A", interval_minutes=5, next_run_at=timezone.now(), last_job=job
        )
        Job.objects.bulk_create(
            [
                Job(station=self.station, kind=Job.Kind.INBOUND, status=Job.Status.COMPLETED)
                for _ in range(101)
            ]
        )
        jobs = station_state(self.station)["jobs"]
        self.assertEqual(len(jobs), 101)
        self.assertEqual(jobs[-1]["id"], str(job.pk))

    def test_scheduled_count_defers_once_while_scope_is_busy_and_retries_next_tick(self):
        """范围内有活动作业时记录 deferred_busy，审计只写一次，并在空闲后继续启动。"""
        schedule = self.act("schedule.create", scope="A", interval_minutes=5)["schedule"]
        self.due(schedule)
        due_at = self.station.schedules.get(pk=schedule["id"]).next_run_at
        # 用一条待派发的入库作业占用范围 A 的预留位。
        self.storage.reserved_by = Job.objects.create(
            station=self.station, kind=Job.Kind.INBOUND, status=Job.Status.PENDING
        )
        self.storage.save(update_fields=["reserved_by"])
        tick()
        row = station_state(self.station)["schedules"][0]
        self.assertEqual(row["last_result"], "deferred_busy")
        self.assertIsNotNone(row["last_attempt_at"])
        self.assertEqual(row["next_run_at"], due_at.isoformat())
        self.assertEqual(
            self.station.audit.filter(action="schedule.deferred").count(), 1
        )
        # 延期不推进 next_run_at，下一周期继续尝试；再次延期不重复写审计。
        tick()
        self.assertEqual(
            self.station.audit.filter(action="schedule.deferred").count(), 1
        )
        Slot.objects.filter(pk=self.storage.pk).update(reserved_by=None)
        tick()
        row = station_state(self.station)["schedules"][0]
        self.assertEqual(row["last_result"], "started")
        self.assertIsNotNone(row["last_job_id"])

    def test_scheduled_count_waits_while_station_is_paused_and_starts_after_resume(self):
        """站点暂停期间不触发盘点也不写失败记录，恢复后下一次 tick 立即启动。"""
        schedule = self.act("schedule.create", scope="all", interval_minutes=5)["schedule"]
        self.due(schedule)
        Station.objects.filter(pk=self.station.pk).update(status="paused")
        tick()
        row = station_state(self.station)["schedules"][0]
        self.assertEqual((row["last_result"], row["last_attempt_at"]), ("", None))
        self.assertFalse(self.station.jobs.exists())
        Station.objects.filter(pk=self.station.pk).update(status="ready")
        tick()
        row = station_state(self.station)["schedules"][0]
        self.assertEqual(row["last_result"], "started")
        self.assertIsNotNone(row["last_job_id"])

    def test_job_projection_reports_latest_change_across_lines_and_reviews(self):
        """最近变更取创建、设备到达、观测与复核中最晚的时间。"""
        job = self.inbound()["id"]
        self.act("stocktake.start", scope="all")
        count = self.station.jobs.get(kind=Job.Kind.STOCKTAKE)
        self.act(
            "stocktake.observe",
            job_id=str(count.pk),
            slot_id=str(self.storage.pk),
            barcode="BOX-001",
        )
        Observation.objects.filter(job=count).update(
            observed_at=timezone.now() + timedelta(minutes=5)
        )
        state = station_state(self.station)
        inbound = next(row for row in state["jobs"] if row["id"] == job)
        stocktake = next(row for row in state["jobs"] if row["id"] == str(count.pk))
        self.assertGreaterEqual(stocktake["updated_at"], inbound["updated_at"])
        self.assertEqual(
            stocktake["updated_at"],
            Observation.objects.get(job=count, slot=self.storage).observed_at.isoformat(),
        )

    def test_stocktake_reviews_differences_row_by_row_and_finalizes_once(self):
        self.inbound()
        other = Slot.objects.create(
            station=self.station, code="A2", zone="A", cabinet="A", kind="storage", barcode="BOX-002"
        )
        job = self.act("stocktake.start", scope="all")["job"]
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.storage.pk), barcode="BOX-009")
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(other.pk), barcode=None)
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.buffer.pk), barcode="BOX-003")
        submitted = self.act("stocktake.submit", job_id=job["id"])["job"]
        self.assertEqual([row["kind"] for row in submitted["differences"]], ["mismatch", "missing", "extra"])
        self.assertTrue(all(row["decision"] == "" for row in submitted["differences"]))
        storage, buffer = str(self.storage.pk), str(self.buffer.pk)
        unknown = self.act("stocktake.review", job_id=job["id"], decisions=[
            {"slot_id": str(uuid4()), "decision": "apply", "reason": "复核"},
        ])
        self.assertEqual((unknown["reviewed"], unknown["failed"][0]["code"]), (0, "NOT_FOUND"))
        self.act("control", command="pause")
        first = self.act("stocktake.review", job_id=job["id"], decisions=[
            {"slot_id": storage, "decision": "apply", "reason": "实盘确认"},
        ])
        self.assertEqual((first["reviewed"], first["failed"], first["remaining"]), (1, [], 2))
        self.storage.refresh_from_db()
        self.assertEqual(self.storage.barcode, "BOX-009")
        self.assertEqual(first["job"]["status"], "awaiting_review")
        self.assertEqual(first["job"]["differences"][0]["decision"], "apply")
        self.assertEqual(first["job"]["differences"][0]["reviewed_by"], "system")
        self.assertEqual(self.station.outbox.get(kind=Outbox.Kind.ADJUST).payload["changes"], [
            {"slot_id": storage, "before": "BOX-001", "after": "BOX-009"},
        ])
        audit = self.station.audit.filter(action="stocktake.review")
        self.assertEqual(audit.count(), 1)
        self.assertIn("BOX-001→BOX-009", audit.get().detail)
        self.assertIn("实盘确认", audit.get().detail)
        repeated = self.act("stocktake.review", job_id=job["id"], decisions=[
            {"slot_id": storage, "decision": "apply", "reason": "实盘确认"},
        ])
        self.assertEqual((repeated["reviewed"], repeated["remaining"]), (1, 2))
        self.assertEqual(self.station.audit.filter(action="stocktake.review").count(), 1)
        self.assertEqual(self.station.outbox.filter(kind=Outbox.Kind.ADJUST).count(), 1)
        conflict = self.act("stocktake.review", job_id=job["id"], decisions=[
            {"slot_id": storage, "decision": "keep"},
            {"slot_id": str(other.pk), "decision": "apply", "reason": "重读确认"},
            {"slot_id": buffer, "decision": "apply", "reason": "多出物料"},
        ])
        self.assertEqual(conflict["reviewed"], 2)
        self.assertEqual(conflict["remaining"], 0)
        self.assertEqual(conflict["failed"][0]["code"], "ALREADY_REVIEWED")
        other.refresh_from_db()
        self.assertIsNone(other.barcode)
        self.buffer.refresh_from_db()
        self.assertEqual(self.buffer.barcode, "BOX-003")
        self.assertEqual(conflict["job"]["status"], "completed")
        self.assertFalse(self.station.slots.filter(reserved_by__isnull=False).exists())
        self.assertEqual(
            self.station.outbox.get(kind=Outbox.Kind.SNAPSHOT).payload["barcodes"],
            ["BOX-003", "BOX-009"],
        )
        self.assertEqual(self.station.outbox.filter(kind=Outbox.Kind.ADJUST).count(), 2)
        self.assertEqual(self.station.audit.filter(action="stocktake.review").count(), 3)
        self.assertEqual(self.station.audit.filter(action="stocktake.complete").count(), 1)
        again = self.act("stocktake.review", job_id=job["id"], decisions=[
            {"slot_id": storage, "decision": "apply", "reason": "实盘确认"},
        ])
        self.assertEqual((again["reviewed"], again["remaining"], again["job"]["status"]), (1, 0, "completed"))
        self.assertEqual(self.station.outbox.filter(kind=Outbox.Kind.SNAPSHOT).count(), 1)

    def test_stocktake_rejects_batches_that_would_duplicate_barcodes(self):
        self.inbound()
        other = Slot.objects.create(
            station=self.station, code="A2", zone="A", cabinet="A", kind="storage", barcode="BOX-002"
        )
        job = self.act("stocktake.start", scope="all")["job"]
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.storage.pk), barcode="BOX-002")
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(other.pk), barcode=None)
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.buffer.pk), barcode=None)
        self.act("stocktake.submit", job_id=job["id"])
        storage, other_id = str(self.storage.pk), str(other.pk)
        # A2 的账面仍占用 BOX-002，单独把 A1 改为 BOX-002 会违反站内条码唯一。
        with self.assertRaises(DomainError) as duplicate:
            self.act("stocktake.review", job_id=job["id"], decisions=[
                {"slot_id": storage, "decision": "apply", "reason": "物料在 A1"},
            ])
        self.assertEqual(duplicate.exception.code, "DUPLICATE_BARCODE")
        self.storage.refresh_from_db()
        self.assertEqual(self.storage.barcode, "BOX-001")
        count = self.station.jobs.get(kind="stocktake")
        undecided = [
            row for row in count.observations.all()
            if (row.read_failed or row.expected != row.observed) and not row.decision
        ]
        self.assertEqual(len(undecided), 2)
        swapped = self.act("stocktake.review", job_id=job["id"], decisions=[
            {"slot_id": storage, "decision": "apply", "reason": "物料在 A1"},
            {"slot_id": other_id, "decision": "apply", "reason": "A2 已空"},
        ])
        self.assertEqual((swapped["reviewed"], swapped["remaining"], swapped["job"]["status"]), (2, 0, "completed"))
        self.storage.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((self.storage.barcode, other.barcode), ("BOX-002", None))
        row = self.station.jobs.get(kind="stocktake").observations.get(slot=other.pk)
        self.assertEqual((row.decision, row.reason, row.reviewed_by), ("apply", "A2 已空", "system"))
        self.assertTrue(row.reviewed_at)
        self.assertEqual(self.station.outbox.get(kind=Outbox.Kind.SNAPSHOT).payload["barcodes"], ["BOX-002"])

    def test_stocktake_read_failure_can_be_reread_or_kept(self):
        self.inbound()
        other = Slot.objects.create(
            station=self.station, code="A2", zone="A", cabinet="A", kind="storage", barcode="BOX-002"
        )
        job = self.act("stocktake.start", scope="all")["job"]
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.storage.pk), read_failed=True)
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(other.pk), read_failed=True)
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.buffer.pk), barcode=None)
        self.storage.refresh_from_db()
        self.assertTrue(self.storage.unknown)
        self.assertEqual(self.station.jobs.get(kind="stocktake").status, "running")
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.storage.pk), barcode="BOX-001")
        submitted = self.act("stocktake.submit", job_id=job["id"])["job"]
        self.assertEqual([row["kind"] for row in submitted["differences"]], ["read_failed"])
        self.assertEqual(submitted["differences"][0]["slot_id"], str(other.pk))
        self.assertTrue(submitted["differences"][0]["read_failed"])
        with self.assertRaises(DomainError):
            self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.storage.pk), barcode="BOX-009")
        rejected = self.act("stocktake.review", job_id=job["id"], decisions=[
            {"slot_id": str(other.pk), "decision": "apply"},
        ])
        self.assertEqual(rejected["failed"][0]["code"], "READ_FAILED")
        reread = self.act("stocktake.observe", job_id=job["id"], slot_id=str(other.pk), barcode="BOX-002")
        self.assertEqual(reread["job"]["differences"], [])
        self.assertEqual(reread["job"]["status"], "awaiting_review")
        other.refresh_from_db()
        self.assertTrue(other.unknown)
        kept = self.act("stocktake.review", job_id=job["id"], decisions=[])
        self.assertEqual((kept["remaining"], kept["job"]["status"]), (0, "completed"))
        other.refresh_from_db()
        self.assertEqual((other.barcode, other.unknown), ("BOX-002", False))
        self.assertEqual(self.station.outbox.get().kind, Outbox.Kind.SNAPSHOT)

    def test_return_requires_prior_matching_outbound(self):
        self.inbound()
        job = self.dispatch("ORDER-01", "BOX-001")
        tick()
        tick()
        source_job_id, source_line_id = job["id"], job["lines"][0]["id"]
        self.act("outbound.confirm", job_id=source_job_id, line_id=source_line_id)
        self.act("simulator.buffer", buffer_id=self.buffer.pk, barcode="BOX-001")
        coordinates = {
            "barcode": "BOX-001",
            "slot_id": str(self.storage.pk),
            "buffer_id": str(self.buffer.pk),
        }
        with self.assertRaises(DomainError):
            self.act("return.start", reference="OTHER-ORDER", **coordinates)
        with self.assertRaises(DomainError) as duplicate:
            self.act("inbound.start", **coordinates)
        self.assertEqual(duplicate.exception.code, "RETURN_REQUIRED")
        job = self.act("return.start", reference="ORDER-01", **coordinates)["job"]
        source = job["lines"][0]["return_source"]
        self.assertEqual((source["job_id"], source["line_id"]), (source_job_id, source_line_id))
        tick()
        tick()
        self.assertFalse(self.station.outbox.filter(kind=Outbox.Kind.RETURN).exists())
        self.act("return.confirm", job_id=job["id"])
        self.act("return.confirm", job_id=job["id"])
        self.assertEqual(
            self.station.outbox.get(kind=Outbox.Kind.RETURN).payload,
            {"barcode": "BOX-001", "reference": "ORDER-01",
             "source_job_id": source_job_id, "source_line_id": source_line_id},
        )
        count = self.act("stocktake.start", scope="A")["job"]
        self.act(
            "stocktake.observe", job_id=count["id"], slot_id=str(self.storage.pk), barcode=None
        )
        self.act("stocktake.submit", job_id=count["id"])
        self.act("stocktake.approve", job_id=count["id"])
        self.act("simulator.buffer", buffer_id=self.buffer.pk, barcode="BOX-001")
        with self.assertRaises(DomainError):
            self.act("return.start", reference="ORDER-01", **coordinates)

    def test_interrupted_handoff_recovers_through_reviewed_observation(self):
        self.inbound()
        job = self.dispatch("ORDER-01", "BOX-001")
        tick()
        tick()
        self.act("simulator.configure", online=False)
        state = station_state(self.station)
        self.assertEqual(state["slots"][1]["status"], "unknown")
        self.assertEqual(state["slots"][1]["barcode"], "BOX-001")
        self.assertFalse(state["outbox"])
        self.assertEqual(state["jobs"][0]["status"], "failed")
        self.assertEqual(state["jobs"][0]["lines"][0]["status"], "failed")
        self.assertEqual(state["jobs"][0]["lines"][0]["last_known"]["unknown"], True)
        self.assertEqual(
            [todo["kind"] for todo in state["todos"] if todo["status"] == "open"], ["review"]
        )
        self.assertEqual(self.station.todos.get(kind=Todo.Kind.PICKUP).decision, "interrupted")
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
        review = self.station.todos.get(kind=Todo.Kind.REVIEW)
        self.assertEqual((review.status, review.decision), ("done", "observed"))

    def test_terminating_in_transit_marks_both_positions_for_review(self):
        self.inbound()
        job = self.dispatch("ORDER-01", "BOX-001")
        terminated = self.act("outbound.terminate", job_id=job["id"])["job"]
        line = terminated["lines"][0]
        self.assertEqual(line["status"], "cancelled")
        self.assertEqual(line["last_known"], {"slot_id": str(self.storage.pk), "code": "A1", "unknown": True})
        self.assertIsNone(line["arrived_at"])
        self.storage.refresh_from_db()
        self.buffer.refresh_from_db()
        self.assertTrue(self.storage.unknown and self.buffer.unknown)
        self.assertEqual(self.storage.barcode, "BOX-001")
        self.assertIsNone(self.buffer.barcode)
        self.assertFalse(self.station.slots.filter(reserved_by__isnull=False).exists())
        self.assertFalse(self.station.outbox.exists())
        self.assertEqual(terminated["status"], "cancelled")
        self.assertFalse(self.station.todos.filter(kind=Todo.Kind.PICKUP).exists())
        review = self.station.todos.get(kind=Todo.Kind.REVIEW)
        self.assertEqual(review.status, Todo.Status.OPEN)
        with self.assertRaises(DomainError):
            self.act("outbound.terminate", job_id=job["id"])
        # 盘点核实：来源位已空，板料停在交接位。两处都核实后待办才关闭。
        count = self.act("stocktake.start", scope="all")["job"]
        self.act("stocktake.observe", job_id=count["id"], slot_id=str(self.storage.pk), barcode=None)
        self.act("stocktake.observe", job_id=count["id"], slot_id=str(self.buffer.pk), barcode="BOX-001")
        self.act("stocktake.submit", job_id=count["id"])
        partial = self.act("stocktake.review", job_id=count["id"], decisions=[
            {"slot_id": str(self.storage.pk), "decision": "apply", "reason": "来源位已空"},
        ])
        self.assertEqual((partial["reviewed"], partial["remaining"]), (1, 1))
        self.storage.refresh_from_db()
        self.assertEqual((self.storage.barcode, self.storage.unknown), (None, False))
        review.refresh_from_db()
        self.assertEqual(review.status, Todo.Status.OPEN)
        self.act("stocktake.review", job_id=count["id"], decisions=[
            {"slot_id": str(self.buffer.pk), "decision": "apply", "reason": "板料在交接位"},
        ])
        self.buffer.refresh_from_db()
        self.assertEqual((self.buffer.barcode, self.buffer.unknown), ("BOX-001", False))
        review.refresh_from_db()
        self.assertEqual((review.status, review.decision), ("done", "observed"))

    def test_mixed_outbound_termination_keeps_completed_pickup_and_out_fact(self):
        self.inbound()
        Slot.objects.create(
            station=self.station, code="A2", zone="A", cabinet="A", kind="storage", barcode="BOX-002"
        )
        job = self.dispatch("ORDER-01", "BOX-001", "BOX-002")
        first, _ = job["lines"]
        tick()
        self.act("outbound.confirm", job_id=job["id"], line_id=first["id"])
        tick()
        tick()
        self.assertEqual(self.station.todos.filter(kind=Todo.Kind.PICKUP, status=Todo.Status.OPEN).count(), 1)
        terminated = self.act("outbound.terminate", job_id=job["id"], reason="剩余不再领取")
        lines = terminated["job"]["lines"]
        self.assertEqual([line["status"] for line in lines], ["completed", "cancelled"])
        self.assertEqual(lines[1]["last_known"]["slot_id"], str(self.buffer.pk))
        self.assertEqual(terminated["job"]["status"], "cancelled")
        self.assertEqual(self.station.outbox.filter(kind=Outbox.Kind.OUT).count(), 1)
        self.assertEqual(self.station.outbox.get().payload["line_id"], first["id"])
        self.assertEqual(
            sorted(self.station.todos.values_list("decision", flat=True)), ["picked", "terminated"]
        )
        self.assertFalse(self.station.todos.filter(status=Todo.Status.OPEN).exists())
        self.buffer.refresh_from_db()
        self.assertEqual(self.buffer.barcode, "BOX-002")

    def test_device_offline_during_transit_requires_review_and_keeps_no_out(self):
        self.inbound()
        self.dispatch("ORDER-01", "BOX-001")
        self.act("simulator.configure", online=False)
        state = station_state(self.station)
        self.assertEqual(state["jobs"][0]["status"], "failed")
        self.assertEqual(state["jobs"][0]["lines"][0]["last_known"]["unknown"], True)
        self.assertEqual(state["slots"][0]["status"], "unknown")
        self.assertEqual(state["slots"][1]["status"], "unknown")
        self.assertFalse(state["outbox"])
        self.assertTrue(self.station.alarms.filter(code="HANDOFF_UNCERTAIN", status="open").exists())
        self.assertEqual(self.station.todos.get().kind, Todo.Kind.REVIEW)
        self.act("simulator.configure", online=True)
        tick()
        self.assertEqual(station_state(self.station)["slots"][0]["barcode"], "BOX-001")
        self.assertIsNone(self.station.slots.get(pk=self.buffer.pk).barcode)

    def test_stocktake_review_todo_opens_once_and_closes_with_the_job(self):
        self.inbound()
        job = self.act("stocktake.start", scope="all")["job"]
        self.assertFalse(self.station.todos.exists())
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.storage.pk), barcode=None)
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.buffer.pk), barcode=None)
        self.act("stocktake.submit", job_id=job["id"])
        tick()
        todo = self.station.todos.get(kind="stocktake")
        self.assertEqual((todo.status, todo.priority, todo.line_id), ("open", "medium", None))
        self.assertIn("1 项差异", todo.message)
        state = station_state(self.station)
        listed = [row for row in state["todos"] if row["id"] == str(todo.pk)]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["link"], {"label": "查看差异", "to": "stocktake"})
        self.assertEqual(listed[0]["remaining"], 1)
        self.assertEqual(listed[0]["actions"], [])
        self.act("stocktake.review", job_id=job["id"], decisions=[
            {"slot_id": str(self.storage.pk), "decision": "apply", "reason": "已核实"},
        ])
        todo.refresh_from_db()
        self.assertEqual((todo.status, todo.decision, todo.resolved_by), ("done", "reviewed", "system"))

    def test_cancelling_a_count_closes_its_review_todo(self):
        self.inbound()
        job = self.act("stocktake.start", scope="A")["job"]
        self.act("stocktake.observe", job_id=job["id"], slot_id=str(self.storage.pk), barcode=None)
        self.act("stocktake.submit", job_id=job["id"])
        self.act("job.cancel", job_id=job["id"])
        todo = self.station.todos.get(kind="stocktake")
        self.assertEqual((todo.status, todo.decision), ("done", "cancelled"))

    def test_open_todos_are_ordered_by_priority_then_age(self):
        self.inbound()
        count = self.act("stocktake.start", scope="A")["job"]
        self.act("stocktake.observe", job_id=count["id"], slot_id=str(self.storage.pk), barcode=None)
        self.act("stocktake.submit", job_id=count["id"])
        Slot.objects.create(
            station=self.station, code="A2", zone="A", cabinet="A", kind="storage", barcode="BOX-002"
        )
        Slot.objects.create(station=self.station, code="B2", zone="B", cabinet="B", kind="buffer")
        self.dispatch("ORDER-01", "BOX-002")
        terminated = self.station.jobs.get(kind="outbound")
        self.act("outbound.terminate", job_id=str(terminated.pk))
        self.act("stocktake.review", job_id=count["id"], decisions=[
            {"slot_id": str(self.storage.pk), "decision": "keep", "reason": "账面无误"},
        ])
        # 盘点复核待办（中）最先创建并已关闭；位置核对（高）其次，取板（中）最后；高优先级排在前面。
        picked = self.dispatch("ORDER-02", "BOX-001")
        tick()
        tick()
        kinds = [todo["kind"] for todo in station_state(self.station)["todos"] if todo["status"] == "open"]
        self.assertEqual(kinds, ["review", "pickup"])
        pickup = self.station.todos.get(kind="pickup")
        self.assertEqual(picked["id"], str(pickup.job_id))
        row = next(t for t in station_state(self.station)["todos"] if t["id"] == str(pickup.pk))
        self.assertEqual([action["name"] for action in row["actions"]], ["outbound.confirm", "outbound.terminate"])
        self.assertEqual(row["actions"][0]["args"], {"job_id": picked["id"], "line_id": picked["lines"][0]["id"]})
        self.assertEqual(row["actions"][0]["roles"], ["operator", "reviewer", "admin"])
        self.assertEqual(row["link"], {"label": "查看交接", "to": "outbound"})

    def test_alarm_projection_exposes_guidance_job_and_server_decisions(self):
        self.inbound()
        job = self.dispatch("ORDER-01", "BOX-001")
        tick()
        tick()
        self.act("simulator.configure", online=False)
        alarm = next(row for row in station_state(self.station)["alarms"] if row["code"] == "HANDOFF_UNCERTAIN")
        self.assertEqual(alarm["job_id"], job["id"])
        self.assertTrue(alarm["guidance"])
        self.assertEqual(
            [(action["name"], action["args"]["decision"]) for action in alarm["actions"]],
            [("alarm.resolve", "acknowledge"), ("alarm.resolve", "terminate")],
        )
        self.assertEqual(alarm["actions"][0]["roles"], ["operator", "reviewer", "admin"])
        unknown = Alarm.objects.create(
            station=self.station, code="VENDOR_42", message="厂商原始码", severity="critical"
        )
        row = next(a for a in station_state(self.station)["alarms"] if a["id"] == str(unknown.pk))
        self.assertIn("未登记", row["guidance"])
        self.act("alarm.resolve", alarm_id=alarm["id"], decision="acknowledge")
        row = next(a for a in station_state(self.station)["alarms"] if a["id"] == alarm["id"])
        self.assertEqual(row["actions"], [])
        self.assertEqual(row["status"], "acknowledged")

    def test_trace_assembles_barcode_lifecycle_in_time_order(self):
        self.inbound("BOX-001")
        job = self.dispatch("ORDER-01", "BOX-001")
        tick()
        tick()
        self.act("outbound.confirm", job_id=job["id"], line_id=job["lines"][0]["id"])
        self.act("simulator.buffer", buffer_id=self.buffer.pk, barcode="BOX-001")
        other = Slot.objects.create(station=self.station, code="A3", zone="A", cabinet="A", kind="storage")
        self.act("return.start", barcode="BOX-001", reference="ORDER-01", slot_id=str(other.pk),
                 buffer_id=str(self.buffer.pk), source_line_id=job["lines"][0]["id"])
        tick()
        tick()
        self.act("return.confirm", job_id=str(self.station.jobs.get(kind="return").pk))
        Alarm.objects.create(
            station=self.station, code="TEST-LINKED", message="关联出库作业", job=Job.objects.get(pk=job["id"])
        )
        count = self.act("stocktake.start", scope="A")["job"]
        self.act("stocktake.observe", job_id=count["id"], slot_id=str(self.storage.pk), barcode=None)
        self.act("stocktake.observe", job_id=count["id"], slot_id=str(other.pk), barcode=None)
        self.act("stocktake.submit", job_id=count["id"])
        self.act("stocktake.review", job_id=count["id"], decisions=[
            {"slot_id": str(other.pk), "decision": "apply", "reason": "核实为空"},
        ])
        result = trace(self.station, "BOX-001")
        self.assertIsNone(result["current"])
        kinds = [row["kind"] for row in result["records"]]
        self.assertIn("inbound", kinds)
        self.assertIn("move", kinds)
        self.assertIn("outbound", kinds)
        self.assertIn("return", kinds)
        self.assertIn("stocktake", kinds)
        self.assertIn("event", kinds)
        self.assertIn("todo", kinds)
        self.assertIn("alarm", kinds)
        self.assertIn("audit", kinds)
        self.assertEqual(kinds.count("alarm"), 1)
        self.assertEqual(kinds.count("todo"), 2)
        times = [row["at"] for row in result["records"]]
        self.assertEqual(times, sorted(times))
        outbound = next(row for row in result["records"] if row["kind"] == "outbound")
        self.assertEqual((outbound["reference"], outbound["status"]), ("ORDER-01", "completed"))
        events = [row for row in result["records"] if row["kind"] == "event"]
        self.assertEqual(
            sorted(row["detail"] for row in events),
            ["ADJUST 事实 · BOX-001→空位", "OUT 事实", "RETURN 事实"],
        )
        self.assertEqual(len([row for row in events if row["detail"] == "OUT 事实"]), 1)
        with self.assertRaises(DomainError) as missing:
            trace(self.station, "NOPE-001")
        self.assertEqual(missing.exception.code, "TRACE_NOT_FOUND")
        with self.assertRaises(DomainError) as blank:
            trace(self.station, "  ")
        self.assertEqual(blank.exception.code, "INVALID_BARCODE")

    def test_records_filters_and_paginates_alarm_audit_and_job_history(self):
        self.inbound()
        self.act("control", command="pause")
        self.act("control", command="resume")
        Alarm.objects.create(station=self.station, code="LOW-1", message="低级别", severity="low")
        Alarm.objects.create(station=self.station, code="HIGH-1", message="高级别", severity="high")
        alarms = records(self.station, {"kind": "alarms", "severity": "high"})
        self.assertEqual([row["code"] for row in alarms["items"]], ["HIGH-1"])
        self.assertEqual((alarms["total"], alarms["page"], alarms["page_size"]), (1, 1, 25))
        paged = records(self.station, {"kind": "alarms", "page_size": 1, "page": 2})
        self.assertEqual((paged["total"], len(paged["items"])), (2, 1))
        audit = records(self.station, {"kind": "audit", "action": "control.resume", "actor": "system"})
        self.assertEqual([row["action"] for row in audit["items"]], ["control.resume"])
        jobs = records(self.station, {"kind": "jobs", "reference": "ORDER-01"})
        self.assertEqual(jobs["total"], 0)
        jobs = records(self.station, {"kind": "jobs", "barcode": "BOX-001"})
        self.assertEqual([row["kind"] for row in jobs["items"]], ["inbound"])
        since = (timezone.now() + timedelta(days=1)).isoformat()
        self.assertEqual(records(self.station, {"kind": "alarms", "since": since})["total"], 0)
        for params in ({"page": 0}, {"page_size": 101}, {"kind": "slots"}, {"since": "not-a-date"}):
            with self.assertRaises(DomainError) as invalid:
                records(self.station, params)
            self.assertEqual(invalid.exception.code, "INVALID_RECORDS_QUERY")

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
