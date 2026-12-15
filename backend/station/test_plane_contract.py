"""plane-material.v1 契约用例：用按契约行事的 Plane 替身验证 Relya 适配层。"""

import json
from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from django.test import Client
from django.utils import timezone

from . import material
from .models import Alarm, DeliveryReceipt, Intent, Job, MaterialBinding, Outbox, Slot, Station
from .services import DomainError, perform, station_state, tick

TOKEN = "contract-token"
WORKSPACE = "ws-contract"
PREFIX = f"/api/research/workspaces/{WORKSPACE}/reagent-integrations/"
LOT_A, LOT_B = str(uuid4()), str(uuid4())


def _error(code, message, status):
    return httpx.Response(status, json={"error_code": code, "message": message})


class FakePlane:
    """按契约草案 v1.1 行事的 Plane 替身：校验、幂等、时偏、余额与盘点单。"""

    def __init__(self, station_id="ST-1", location_id="LOC-1", lots=None, withdrawals=None):
        self.station_id = station_id
        self.location_id = location_id
        self.lots = lots if lots is not None else {LOT_A: Decimal(10), LOT_B: Decimal(1)}
        self.withdrawals = withdrawals if withdrawals is not None else {}
        self.events = {}
        self.snapshots = {}
        self.intents = []
        self.requests = []
        self.skew = False

    def transport(self, fail_first=0):
        state = {"remaining": fail_first}

        def handler(request):
            self.requests.append(request)
            if state["remaining"] > 0:
                state["remaining"] -= 1
                self.handle(request)
                raise httpx.ReadTimeout("lost response", request=request)
            return self.handle(request)

        return httpx.MockTransport(handler)

    def handle(self, request):
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return _error("unauthorized", "bad credential", 401)
        path = request.url.path
        if path == PREFIX + "events/":
            return self._events(request)
        if path == PREFIX + "snapshots/":
            return self._snapshots(request)
        if path == PREFIX + "outbound-intents/":
            return self._intent_list(request)
        return _error("reagent_station_not_found", "unknown path", 404)

    def _parse(self, request, keys):
        try:
            body = json.loads(request.content)
        except ValueError:
            return None, _error("reagent_invalid", "invalid json", 400)
        if any(body.get(key) in (None, "", []) for key in keys):
            return None, _error("reagent_invalid", "missing fields", 400)
        return body, None

    def _binding(self, body):
        if body["station_id"] != self.station_id:
            return _error("reagent_station_unbound", "station not bound", 409)
        occurred = timezone.datetime.fromisoformat(body["occurred_at"])
        if self.skew or abs(timezone.now() - occurred) > material.MAX_TIME_SKEW:
            return _error("reagent_event_time_skew", "time skew", 422)
        return None

    def _events(self, request):
        body, failure = self._parse(
            request, ("event_id", "station_id", "occurred_at", "event_type", "lines")
        )
        if failure:
            return failure
        if body["event_type"] not in material.EVENT_TYPES:
            return _error("reagent_invalid", "IN is not accepted", 400)
        if failure := self._binding(body):
            return failure
        fingerprint = material.digest(body)
        first = self.events.get(body["event_id"])
        if first is not None:
            if first[0] != fingerprint:
                return _error("reagent_event_conflict", "payload differs", 409)
            return httpx.Response(200, json={**first[1], "replayed": True})
        if body["event_type"] in ("OUT", "RETURN"):
            withdrawal = (body.get("source") or {}).get("withdrawal_id")
            if not withdrawal:
                return _error("reagent_invalid", "withdrawal required", 400)
            if self.withdrawals.get(withdrawal) != "ISSUED":
                return _error("reagent_withdrawal_state", "withdrawal not issued", 409)
        for line in body["lines"]:
            if line["lot_id"] not in self.lots:
                return _error("reagent_lot_not_found", "lot unknown", 404)
            if line.get("location_id") != self.location_id:
                return _error("reagent_invalid", "location outside station", 400)
            if Decimal(line["quantity"]) > self.lots[line["lot_id"]]:
                return _error("reagent_stock_insufficient", "not enough stock", 409)
        movements = []
        for line in body["lines"]:
            quantity = Decimal(line["quantity"])
            self.lots[line["lot_id"]] += quantity if body["event_type"] == "RETURN" else -quantity
            movements.append(str(uuid4()))
        response = {
            "schema_version": material.SCHEMA_VERSION,
            "event_id": body["event_id"],
            "status": "PROCESSED",
            "replayed": False,
            "movement_ids": movements,
            "balances": [
                {
                    "lot_id": line["lot_id"],
                    "location_id": line["location_id"],
                    "on_hand": f"{self.lots[line['lot_id']]:.6f}",
                }
                for line in body["lines"]
            ],
        }
        self.events[body["event_id"]] = (fingerprint, response)
        return httpx.Response(200, json=response)

    def _snapshots(self, request):
        body, failure = self._parse(request, ("snapshot_id", "station_id", "captured_at", "lines"))
        if failure:
            return failure
        if failure := self._binding({**body, "occurred_at": body["captured_at"]}):
            return failure
        fingerprint = material.digest(body)
        first = self.snapshots.get(body["snapshot_id"])
        if first is not None:
            if first[0] != fingerprint:
                return _error("reagent_snapshot_conflict", "payload differs", 409)
            return httpx.Response(200, json={**first[1], "replayed": True})
        seen = {line["lot_id"]: Decimal(line["quantity"]) for line in body["lines"]}
        items = []
        for lot_id, quantity in seen.items():
            if lot_id not in self.lots:
                items.append({"lot_id": lot_id, "diff_type": "UNKNOWN_LOT"})
            elif self.lots[lot_id] != quantity:
                items.append(
                    {
                        "lot_id": lot_id,
                        "ledger_quantity": f"{self.lots[lot_id]:.6f}",
                        "snapshot_quantity": f"{quantity:.6f}",
                        "diff_type": "MISMATCH",
                    }
                )
        for lot_id, quantity in self.lots.items():
            if lot_id not in seen and quantity > 0:
                items.append({"lot_id": lot_id, "diff_type": "MISSING"})
        response = {
            "schema_version": material.SCHEMA_VERSION,
            "snapshot_id": body["snapshot_id"],
            "status": "PROCESSED",
            "replayed": False,
            "diff": {"has_diff": bool(items), "items": items},
            "stocktake_id": str(uuid4()) if items else None,
        }
        self.snapshots[body["snapshot_id"]] = (fingerprint, response)
        return httpx.Response(200, json=response)

    def _intent_list(self, request):
        if request.url.params.get("station_id") != self.station_id:
            return _error("reagent_station_unbound", "station not bound", 409)
        return httpx.Response(200, json={"results": self.intents})


@pytest.fixture
def plane(settings):
    fake = FakePlane()
    settings.RELYA_MATERIAL_SINK = "plane"
    settings.PLANE_MATERIAL_BASE_URL = "https://plane.test"
    settings.PLANE_MATERIAL_WORKSPACE = WORKSPACE
    settings.PLANE_MATERIAL_TOKEN = TOKEN
    material.use_transport(fake.transport())
    yield fake
    material.use_transport(None)


def _station(**overrides):
    fields = {
        "slug": "bound",
        "name": "绑定站",
        "plane_station_id": "ST-1",
        "plane_location_id": "LOC-1",
    }
    fields.update(overrides)
    station = Station.objects.create(**fields)
    storage = Slot.objects.create(
        station=station, code="A1", zone="A", cabinet="A", kind="storage", barcode="BOX-001"
    )
    buffer = Slot.objects.create(station=station, code="B1", zone="B", cabinet="B", kind="buffer")
    MaterialBinding.objects.create(station=station, barcode="BOX-001", lot_id=LOT_A)
    Intent.objects.create(station=station, reference=str(uuid4()), barcodes=["BOX-001"])
    return station, storage, buffer


def _picked(station, storage, buffer, settings):
    """完成一次出库取板，产生待投递的 OUT 事实。"""
    intent = station.intents.get()
    job = perform(
        station,
        None,
        "outbound.start",
        {"reference": intent.reference, "barcodes": ["BOX-001"]},
    )["job"]
    tick()
    tick()
    perform(
        station, None, "outbound.confirm", {"job_id": job["id"], "line_id": job["lines"][0]["id"]}
    )
    return station.outbox.get(kind=Outbox.Kind.OUT)


@pytest.mark.django_db
def test_out_event_is_delivered_with_contract_payload_and_plane_receipt(plane, settings):
    station, storage, buffer = _station()
    event = _picked(station, storage, buffer, settings)
    plane.withdrawals[event.payload["reference"]] = "ISSUED"
    tick()
    event.refresh_from_db()
    assert event.status == Outbox.Status.DELIVERED
    request = plane.requests[-1]
    assert request.method == "POST" and request.url.path == PREFIX + "events/"
    assert request.headers["Idempotency-Key"] == str(event.pk)
    body = json.loads(request.content)
    assert body == {
        "event_id": str(event.pk),
        "station_id": "ST-1",
        "occurred_at": event.occurred_at.isoformat(),
        "event_type": "OUT",
        "source": {"withdrawal_id": event.payload["reference"]},
        "lines": [{"lot_id": LOT_A, "quantity": "1.000000", "unit": "EA", "location_id": "LOC-1"}],
    }
    receipt = DeliveryReceipt.objects.get(event=event)
    assert receipt.mode == "plane" and receipt.replayed is False
    assert len(receipt.response["movement_ids"]) == 1
    assert plane.lots[LOT_A] == Decimal(9)
    state = station_state(station)
    assert state["material_sink"] == "plane"
    assert next(row for row in state["outbox"] if row["id"] == str(event.pk))["receipt"] == {
        "mode": "plane",
        "replayed": False,
        "received_at": receipt.received_at.isoformat(),
    }


@pytest.mark.django_db
def test_lost_response_replays_first_result_and_conflict_is_held(plane, settings):
    station, storage, buffer = _station()
    material.use_transport(plane.transport(fail_first=1))
    event = _picked(station, storage, buffer, settings)
    plane.withdrawals[event.payload["reference"]] = "ISSUED"
    tick()
    event.refresh_from_db()
    assert (event.status, event.attempts) == (Outbox.Status.RETRY, 1)
    assert not DeliveryReceipt.objects.exists()
    Outbox.objects.filter(pk=event.pk).update(next_attempt_at=timezone.now() - timedelta(seconds=1))
    tick()
    event.refresh_from_db()
    assert event.status == Outbox.Status.DELIVERED
    receipt = DeliveryReceipt.objects.get(event=event)
    assert receipt.replayed is True
    assert plane.lots[LOT_A] == Decimal(9)
    assert len(plane.requests) == 2

    other, other_storage, other_buffer = _station(slug="second")
    other_event = _picked(other, other_storage, other_buffer, settings)
    plane.events[str(other_event.pk)] = (
        "different-payload",
        {
            "schema_version": material.SCHEMA_VERSION,
            "event_id": str(other_event.pk),
            "status": "PROCESSED",
            "replayed": False,
            "movement_ids": [],
            "balances": [],
        },
    )
    plane.withdrawals[other_event.payload["reference"]] = "ISSUED"
    tick()
    other_event.refresh_from_db()
    assert other_event.status == Outbox.Status.DEAD_LETTER
    assert Alarm.objects.get(station=other, code="reagent_event_conflict").status == "open"
    assert not DeliveryReceipt.objects.filter(event=other_event).exists()
    assert other.audit.filter(action="outbox.dead_letter").exists()


@pytest.mark.django_db
def test_unmapped_lot_is_held_until_bound(plane, settings):
    station, storage, buffer = _station()
    MaterialBinding.objects.all().delete()
    event = _picked(station, storage, buffer, settings)
    tick()
    event.refresh_from_db()
    assert event.status == Outbox.Status.DEAD_LETTER
    assert station.alarms.get(code="reagent_lot_not_found").job_id == event.job_id
    assert plane.requests == []
    MaterialBinding.objects.create(station=station, barcode="BOX-001", lot_id=LOT_A)
    plane.withdrawals[event.payload["reference"]] = "ISSUED"
    perform(station, None, "outbox.retry", {"event_id": str(event.pk)})
    tick()
    event.refresh_from_db()
    assert event.status == Outbox.Status.DELIVERED
    assert DeliveryReceipt.objects.get(event=event).mode == "plane"


@pytest.mark.django_db
def test_time_skew_and_withdrawal_state_rejections_are_not_retried(plane, settings):
    station, storage, buffer = _station()
    event = _picked(station, storage, buffer, settings)
    plane.withdrawals[event.payload["reference"]] = "CANCELLED"
    tick()
    event.refresh_from_db()
    assert (event.status, event.attempts) == (Outbox.Status.DEAD_LETTER, 1)
    assert station.alarms.filter(code="reagent_withdrawal_state", status="open").exists()
    plane.requests.clear()
    MaterialBinding.objects.filter(station=station).delete()
    MaterialBinding.objects.create(station=station, barcode="BOX-001", lot_id=LOT_A)
    plane.withdrawals[event.payload["reference"]] = "ISSUED"
    plane.skew = True
    perform(station, None, "outbox.retry", {"event_id": str(event.pk)})
    tick()
    event.refresh_from_db()
    assert event.status == Outbox.Status.DEAD_LETTER
    assert station.alarms.filter(code="reagent_event_time_skew", status="open").exists()


@pytest.mark.django_db
def test_snapshot_aggregates_lots_and_adjustments_stay_local(plane, settings):
    station, storage, buffer = _station()
    second = Slot.objects.create(
        station=station, code="A2", zone="A", cabinet="A", kind="storage", barcode="BOX-002"
    )
    third = Slot.objects.create(
        station=station, code="A3", zone="A", cabinet="A", kind="storage", barcode="BOX-003"
    )
    MaterialBinding.objects.create(station=station, barcode="BOX-002", lot_id=LOT_A)
    MaterialBinding.objects.create(station=station, barcode="BOX-003", lot_id=LOT_B)
    count = perform(station, None, "stocktake.start", {"scope": "all"})["job"]
    for slot in (storage, second, third, buffer):
        perform(
            station,
            None,
            "stocktake.observe",
            {"job_id": count["id"], "slot_id": str(slot.pk), "barcode": slot.barcode},
        )
    perform(
        station,
        None,
        "stocktake.observe",
        {"job_id": count["id"], "slot_id": str(storage.pk), "barcode": None},
    )
    perform(station, None, "stocktake.submit", {"job_id": count["id"]})
    perform(
        station,
        None,
        "stocktake.review",
        {
            "job_id": count["id"],
            "decisions": [
                {"slot_id": str(storage.pk), "decision": "apply", "reason": "核实为空"},
            ],
        },
    )
    adjust = station.outbox.get(kind=Outbox.Kind.ADJUST)
    snapshot = station.outbox.get(kind=Outbox.Kind.SNAPSHOT)
    tick()
    adjust.refresh_from_db()
    snapshot.refresh_from_db()
    assert adjust.status == Outbox.Status.LOCAL
    assert snapshot.status == Outbox.Status.DELIVERED
    assert [request.url.path for request in plane.requests] == [PREFIX + "snapshots/"]
    body = json.loads(plane.requests[0].content)
    assert body["lines"] == sorted(
        [
            {"lot_id": LOT_A, "quantity": "1.000000", "unit": "EA"},
            {"lot_id": LOT_B, "quantity": "1.000000", "unit": "EA"},
        ],
        key=lambda line: line["lot_id"],
    )
    assert body["station_id"] == "ST-1" and body["snapshot_id"] == str(snapshot.pk)
    receipt = DeliveryReceipt.objects.get(event=snapshot)
    assert receipt.response["stocktake_id"] == plane.snapshots[str(snapshot.pk)][1]["stocktake_id"]
    assert station.audit.filter(action="outbox.local").exists()


@pytest.mark.django_db
def test_intent_sync_creates_revocable_intents_and_blocks_dispatch(plane, settings):
    station, _, _ = _station()
    station.intents.all().delete()
    Slot.objects.create(
        station=station, code="A2", zone="A", cabinet="A", kind="storage", barcode="BOX-002"
    )
    MaterialBinding.objects.create(station=station, barcode="BOX-002", lot_id=LOT_A)
    withdrawal = str(uuid4())
    unknown = str(uuid4())
    plane.withdrawals[withdrawal] = "ISSUED"
    plane.intents = [
        {
            "withdrawal_id": withdrawal,
            "status": "ISSUED",
            "lines": [
                {"lot_id": LOT_A, "quantity": "2.000000", "unit": "EA", "location_id": "LOC-1"}
            ],
        },
        {
            "withdrawal_id": unknown,
            "status": "ISSUED",
            "lines": [
                {
                    "lot_id": str(uuid4()),
                    "quantity": "1.000000",
                    "unit": "EA",
                    "location_id": "LOC-1",
                }
            ],
        },
    ]
    result = perform(station, None, "intents.sync", {})
    assert (result["synced"], result["unmapped"]) == (1, [plane.intents[1]["lines"][0]["lot_id"]])
    intent = station.intents.get()
    assert (intent.source, intent.external_id, intent.status, sorted(intent.barcodes)) == (
        "plane",
        withdrawal,
        "issued",
        ["BOX-001", "BOX-002"],
    )
    assert station.alarms.filter(code="INTENT_LOT_UNMAPPED", status="open").exists()
    listed = station_state(station)["intents"]
    assert [(row["reference"], row["source"], row["status"]) for row in listed] == [
        (withdrawal, "plane", "issued")
    ]
    job = perform(
        station,
        None,
        "outbound.start",
        {"reference": withdrawal, "barcodes": ["BOX-001", "BOX-002"]},
    )["job"]
    tick()
    tick()
    assert Job.objects.get(pk=UUID(job["id"])).status == "awaiting_confirmation"

    plane.intents[0]["status"] = "REVOKED"
    result = perform(station, None, "intents.sync", {})
    assert result["revoked"] == 1
    intent.refresh_from_db()
    assert intent.status == "revoked"
    with pytest.raises(DomainError) as blocked:
        perform(station, None, "outbound.start", {"reference": withdrawal, "barcodes": ["BOX-002"]})
    assert blocked.value.code == "INTENT_REVOKED"
    # 已到交接位的一件仍可确认取走并投递 OUT，待搬运的一件在派发前被阻断。
    perform(station, None, "outbound.confirm", {"job_id": job["id"], "line_id": job["lines"][0]["id"]})
    tick()
    job = Job.objects.get(pk=UUID(job["id"]))
    assert job.status == "failed"
    assert station.alarms.filter(code="INTENT_REVOKED", status="open").exists()
    assert station.outbox.get(kind=Outbox.Kind.OUT).status == Outbox.Status.DELIVERED


@pytest.mark.django_db
def test_simulated_sink_marks_receipts_and_never_guesses_for_plane(settings):
    station, storage, buffer = _station(plane_station_id="", plane_location_id="")
    MaterialBinding.objects.all().delete()
    settings.RELYA_MATERIAL_SINK = "simulated"
    result = perform(station, None, "intents.sync", {})
    assert result == {"source": "simulated", "synced": 0, "revoked": 0, "unmapped": []}
    event = _picked(station, storage, buffer, settings)
    tick()
    event.refresh_from_db()
    assert event.status == Outbox.Status.DELIVERED
    receipt = DeliveryReceipt.objects.get(event=event)
    assert receipt.mode == "simulated"
    assert receipt.digest == material.digest(
        material.event_payload(
            event, material.bindings_for(station, event, simulated=True), simulated=True
        )
    )
    payload = material.event_payload(
        event, material.bindings_for(station, event, simulated=True), simulated=True
    )
    assert payload["station_id"] == "sim:bound"
    assert payload["lines"][0]["lot_id"] == "sim:BOX-001"
    with pytest.raises(material.ContractError) as strict:
        material.event_payload(event, material.bindings_for(station))
    assert strict.value.code == "reagent_station_unbound"


@pytest.mark.django_db
def test_intent_sync_action_requires_operator(plane, django_user_model):
    from .models import Membership

    station = _station()[0]
    user = django_user_model.objects.create_user(username="viewer")
    Membership.objects.create(station=station, user=user, role="viewer")
    client = Client()
    client.force_login(user)
    response = client.post(
        "/api/v1/stations/bound/actions/intents.sync",
        {},
        content_type="application/json",
        HTTP_IDEMPOTENCY_KEY=str(uuid4()),
    )
    assert response.status_code == 403
    assert plane.requests == []
