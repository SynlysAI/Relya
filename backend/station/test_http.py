"""Regression tests for the session and input boundary."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, connections
from django.test import Client
from django.utils import timezone

from station.models import Alarm, Audit, Job, Membership, Slot, Station


@pytest.mark.django_db
def test_session_uses_csrf_and_clears_on_logout(django_user_model):
    """Require CSRF before login and rotate it when the session changes."""
    django_user_model.objects.create_user(username="operator", password="station-test-password")
    client = Client(enforce_csrf_checks=True)
    credentials = {"username": "operator", "password": "station-test-password"}
    assert (
        client.post("/api/v1/session", credentials, content_type="application/json").status_code
        == 403
    )
    assert client.get("/api/v1/session").json() == {"authenticated": False}
    token = client.cookies["csrftoken"].value
    response = client.post(
        "/api/v1/session", credentials, content_type="application/json", HTTP_X_CSRFTOKEN=token
    )
    assert response.json() == {"authenticated": True, "username": "operator"}
    rotated = client.cookies["csrftoken"].value
    assert rotated != token
    assert client.delete("/api/v1/session", HTTP_X_CSRFTOKEN=rotated).status_code == 204
    assert client.get("/api/v1/session").json() == {"authenticated": False}


@pytest.mark.django_db
def test_anonymous_station_access_is_denied():
    """Do not expose station occupancy or history to anonymous callers."""
    assert Client().get("/api/v1/stations").status_code == 403


@pytest.mark.django_db
def test_plane_mode_rejects_a_local_admin_session(settings, django_user_model):
    """确保本地后台登录无法进入 Plane 模式的工作台。"""
    settings.RELYA_AUTH_MODE = "plane"
    admin = django_user_model.objects.create_superuser(username="admin", password="local-secret")
    client = Client()
    client.force_login(admin)

    assert client.get("/admin/").status_code == 200
    assert client.get("/api/v1/session").json() == {"authenticated": False, "login_mode": "plane"}
    response = client.post(
        "/api/v1/session",
        {"username": "admin", "password": "local-secret"},
        content_type="application/json",
    )
    assert response.status_code == 400
    assert client.get("/api/v1/stations").status_code == 403


@pytest.mark.django_db
def test_roles_are_scoped_and_successful_actions_are_replayed(django_user_model):
    """Isolate stations and replay actions only for the owning session and station."""
    user = django_user_model.objects.create_user(username="reviewer")
    station = Station.objects.create(slug="one", name="Station One")
    Station.objects.create(slug="two", name="Station Two")
    membership = Membership.objects.create(station=station, user=user, role="reviewer")
    client = Client()
    client.force_login(user)

    stations = client.get("/api/v1/stations").json()["stations"]
    assert [row["id"] for row in stations] == ["one"]
    assert client.get("/api/v1/stations/two/state").status_code == 404
    assert client.get("/api/v1/stations/one/state").json()["station"]["role"] == "reviewer"

    url = "/api/v1/stations/one/actions/control"
    key = str(uuid4())
    options = {"content_type": "application/json", "HTTP_IDEMPOTENCY_KEY": key}
    first = client.post(url, {"command": "light_on"}, **options)
    assert first.status_code == 200
    assert client.post(url, {"command": "light_on"}, **options).json() == first.json()
    assert client.post(url, {"command": "light_off"}, **options).status_code == 409
    assert (
        client.post(url, {"command": "light_on", "unexpected": "value"}, **options).status_code
        == 400
    )

    membership.role = "viewer"
    membership.save(update_fields=["role"])
    assert client.post(url, {"command": "light_on"}, **options).status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["storage", "buffer"])
def test_slot_disable_validates_live_occupancy_and_audits_reason(django_user_model, kind):
    station = Station.objects.create(slug="one", name="Station One")
    job = Job.objects.create(station=station, kind="stocktake")
    slot = station.slots.create(code="A1", zone="A", cabinet="A", kind=kind)
    user = django_user_model.objects.create_user(username="reviewer")
    membership = Membership.objects.create(station=station, user=user, role="operator")
    client = Client()
    client.force_login(user)
    url = "/api/v1/stations/one/actions/slot.toggle"

    def toggle(enabled, key=None):
        return client.post(
            url,
            {"slot_id": str(slot.id), "enabled": enabled, "reason": "例行维护"},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=key or str(uuid4()),
        )

    assert toggle(False).status_code == 403
    membership.role = "reviewer"
    membership.save(update_fields=["role"])
    for state, code in [
        ({"barcode": "MAT-001"}, "SLOT_OCCUPIED"),
        ({"unknown": True}, "SLOT_UNKNOWN"),
        ({"reserved_by": job}, "SLOT_RESERVED"),
    ]:
        station.slots.update(**({"barcode": None, "unknown": False, "reserved_by": None} | state))
        response = toggle(False)
        assert response.status_code == 409
        assert response.json()["code"] == code
    assert not Audit.objects.exists()
    station.slots.update(reserved_by=None)
    key = str(uuid4())
    assert toggle(False, key).json()["slot"]["allocatable"] is False
    assert toggle(False, key).status_code == 200
    assert "例行维护" in Audit.objects.get().detail
    station.slots.update(barcode="MAT-001", unknown=True)
    enabled = toggle(True).json()["slot"]
    assert enabled["enabled"] and enabled["barcode"] == "MAT-001"
    assert enabled["status"] == "unknown" and not enabled["allocatable"]


@pytest.mark.django_db
def test_buffer_batch_only_changes_local_buffers(django_user_model):
    station = Station.objects.create(slug="batch", name="Batch")
    other = Station.objects.create(slug="other", name="Other")
    local = station.slots.create(code="B1", zone="B", cabinet="B", kind="buffer")
    occupied = station.slots.create(
        code="B2", zone="B", cabinet="B", kind="buffer", barcode="MAT-001",
    )
    storage = station.slots.create(code="S1", zone="A", cabinet="A", kind="storage")
    foreign = other.slots.create(code="B1", zone="B", cabinet="B", kind="buffer")
    user = django_user_model.objects.create_user(username="batch-reviewer")
    Membership.objects.create(station=station, user=user, role="reviewer")
    client = Client()
    client.force_login(user)
    ids = [str(slot.pk) for slot in (local, occupied, foreign, storage)]
    payload = {"slot_ids": [*ids, ids[0]], "enabled": False, "reason": "批量测试"}
    url = "/api/v1/stations/batch/actions/buffer.toggle"
    options = {"content_type": "application/json", "HTTP_IDEMPOTENCY_KEY": str(uuid4())}
    response = client.post(url, payload, **options)
    assert response.status_code == 200
    data = response.json()
    assert data["succeeded"] == ids[:1]
    assert [(item["id"], item["code"]) for item in data["failed"]] == list(
        zip(ids[1:], ["SLOT_OCCUPIED", "NOT_FOUND", "NOT_FOUND"], strict=True)
    )
    assert client.post(url, payload, **options).json() == data
    assert Slot.objects.filter(enabled=False).get().pk == local.pk
    assert Audit.objects.filter(station=station, action="slot.toggle").count() == 1


@pytest.mark.django_db
def test_handoff_termination_and_difference_review_are_role_scoped_and_replayed(django_user_model):
    """Operators terminate handoffs, reviewers decide differences, replays return the first result."""
    station = Station.objects.create(slug="one", name="Station One")
    storage = station.slots.create(code="A1", zone="A", cabinet="A", kind="storage")
    buffer = station.slots.create(code="B1", zone="B", cabinet="B", kind="buffer", barcode="MAT-1")
    outbound = Job.objects.create(station=station, kind="outbound", status="awaiting_confirmation")
    outbound.lines.create(
        barcode="MAT-1", slot=storage, buffer=buffer, status="awaiting_confirmation",
        arrived_at=timezone.now(),
    )
    count = Job.objects.create(station=station, kind="stocktake", status="awaiting_review", scope="all")
    count.observations.create(
        slot=storage, expected=None, observed="MAT-2", recorded=True, observed_at=timezone.now()
    )
    user = django_user_model.objects.create_user(username="member")
    membership = Membership.objects.create(station=station, user=user, role="operator")
    client = Client()
    client.force_login(user)
    base = "/api/v1/stations/one/actions/"
    terminate = {"job_id": str(outbound.pk), "reason": "领用取消"}
    review = {"job_id": str(count.pk), "decisions": [{"slot_id": str(storage.pk), "decision": "keep"}]}
    key = str(uuid4())
    options = {"content_type": "application/json", "HTTP_IDEMPOTENCY_KEY": key}
    first = client.post(f"{base}outbound.terminate", terminate, **options)
    assert first.status_code == 200
    assert first.json()["job"]["lines"][0]["status"] == "cancelled"
    assert client.post(f"{base}outbound.terminate", terminate, **options).json() == first.json()
    assert client.post(f"{base}stocktake.review", review, **options).status_code == 403
    assert Job.objects.get(pk=count.pk).status == "awaiting_review"
    membership.role = "reviewer"
    membership.save(update_fields=["role"])
    assert (
        client.post(
            f"{base}stocktake.review",
            {"job_id": str(count.pk), "decisions": [{"slot_id": str(storage.pk), "choice": "keep"}]},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        ).status_code
        == 400
    )
    decided = client.post(f"{base}stocktake.review", review, content_type="application/json",
                          HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert decided.status_code == 200
    assert decided.json()["job"]["differences"][0]["decision"] == "keep"
    assert storage.barcode is None and not storage.unknown
    membership.role = "viewer"
    membership.save(update_fields=["role"])
    assert client.post(f"{base}outbound.terminate", terminate, **options).status_code == 403


@pytest.mark.django_db
def test_records_and_trace_are_scoped_to_accessible_stations(django_user_model):
    """Members read filtered history and barcode timelines; other stations stay hidden."""
    station = Station.objects.create(slug="one", name="Station One")
    Station.objects.create(slug="two", name="Station Two")
    slot = station.slots.create(code="A1", zone="A", cabinet="A", kind="storage", barcode="MAT-1")
    job = Job.objects.create(station=station, kind="inbound", status="completed")
    job.lines.create(barcode="MAT-1", slot=slot, status="completed", arrived_at=timezone.now())
    Alarm.objects.create(station=station, code="STATION_OFFLINE", message="离线", severity="high")
    low = Alarm.objects.create(station=station, code="LOW-1", message="低级别", severity="low")
    Alarm.objects.filter(pk=low.pk).update(created_at=timezone.now() - timedelta(minutes=5))
    user = django_user_model.objects.create_user(username="viewer")
    Membership.objects.create(station=station, user=user, role="viewer")
    client = Client()
    client.force_login(user)
    assert client.get("/api/v1/stations/two/records").status_code == 404
    assert client.get("/api/v1/stations/two/trace?barcode=MAT-1").status_code == 404

    high = client.get("/api/v1/stations/one/records?kind=alarms&severity=high").json()
    assert (high["total"], [row["code"] for row in high["items"]]) == (1, ["STATION_OFFLINE"])
    assert high["items"][0]["actions"][0]["args"] == {
        "alarm_id": high["items"][0]["id"], "decision": "acknowledge",
    }
    paged = client.get("/api/v1/stations/one/records?kind=alarms&page_size=1&page=2").json()
    assert (paged["total"], [row["code"] for row in paged["items"]]) == (2, ["LOW-1"])
    jobs = client.get("/api/v1/stations/one/records?kind=jobs&barcode=MAT-1").json()
    assert [row["kind"] for row in jobs["items"]] == ["inbound"]
    assert jobs["items"][0]["lines"][0]["arrived_at"]
    assert client.get("/api/v1/stations/one/records?kind=alarms&page=0").status_code == 400
    assert client.get("/api/v1/stations/one/records?kind=slots").status_code == 400
    assert client.get("/api/v1/stations/one/records?kind=alarms&since=yesterday").status_code == 400

    timeline = client.get("/api/v1/stations/one/trace?barcode=MAT-1").json()
    assert timeline["current"]["code"] == "A1"
    assert [row["kind"] for row in timeline["records"]] == ["inbound", "move"]
    missing = client.get("/api/v1/stations/one/trace?barcode=MAT-9")
    assert (missing.status_code, missing.json()["code"]) == (404, "TRACE_NOT_FOUND")
    assert client.get("/api/v1/stations/one/trace").status_code == 400
    assert client.get("/api/v1/stations/one/trace?barcode=").status_code == 400
    Membership.objects.filter(station=station, user=user).delete()
    assert client.get("/api/v1/stations/one/records").status_code == 404
    assert client.get("/api/v1/stations/one/trace?barcode=MAT-1").status_code == 404


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("competing_action", ["inbound.start", "slot.toggle"])
def test_concurrent_requests_cannot_reserve_same_storage_slot(django_user_model, competing_action):
    """Exercise row locking with independent PostgreSQL connections."""
    if connection.vendor != "postgresql":
        pytest.skip("row locking requires PostgreSQL")
    station = Station.objects.create(slug="parallel", name="Parallel")
    storage = Slot.objects.create(station=station, code="A1", zone="A", cabinet="A", kind="storage")
    buffers = [
        Slot.objects.create(
            station=station, code=f"B{index}", zone="B", cabinet="B", kind="buffer",
            barcode=f"B{index}",
        )
        for index in (1, 2)
    ]
    user = django_user_model.objects.create_user(username="parallel-operator")
    Membership.objects.create(station=station, user=user, role="reviewer")
    ready = Barrier(2, timeout=10)

    def submit(action_and_buffer):
        """Submit a competing command after both browser sessions are ready."""
        try:
            action, buffer = action_and_buffer
            client = Client()
            client.force_login(user)
            ready.wait()
            payload = {"slot_id": str(storage.id)}
            if action == "slot.toggle":
                payload.update(enabled=False, reason="并发校验")
            else:
                payload.update(barcode=buffer.code, buffer_id=str(buffer.id))
            response = client.post(
                f"/api/v1/stations/parallel/actions/{action}",
                payload,
                content_type="application/json",
                HTTP_IDEMPOTENCY_KEY=str(uuid4()),
            )
            return response.status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as executor:
        actions = zip(["inbound.start", competing_action], buffers, strict=True)
        assert sorted(executor.map(submit, actions)) == [200, 409]
    storage.refresh_from_db()
    assert storage.enabled == bool(storage.reserved_by_id)
    assert Job.objects.filter(station=station).count() == int(storage.enabled)


@pytest.mark.django_db
def test_health_reports_version_and_database_check(monkeypatch):
    """健康检查对外报告版本和数据库分项状态，数据库失败时保持 503。"""
    from django.conf import settings

    response = Client().get("/api/v1/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["version"] == settings.RELYA_VERSION
    assert payload["checks"] == {"database": {"status": "ok"}}

    def broken_cursor():
        raise DatabaseError("connection refused")

    monkeypatch.setattr(connection, "cursor", broken_cursor)
    response = Client().get("/api/v1/health")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "version": settings.RELYA_VERSION,
        "checks": {"database": {"status": "error"}},
    }
