"""Regression tests for the session and input boundary."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import connection, connections
from django.test import Client

from station.models import Job, Membership, Slot, Station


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


@pytest.mark.django_db(transaction=True)
def test_concurrent_requests_cannot_reserve_same_storage_slot(django_user_model):
    """Exercise row locking with independent PostgreSQL connections."""
    if connection.vendor != "postgresql":
        pytest.skip("row locking requires PostgreSQL")
    station = Station.objects.create(slug="parallel", name="Parallel")
    storage = Slot.objects.create(station=station, code="A1", zone="A", cabinet="A", kind="storage")
    buffers = [
        Slot.objects.create(station=station, code=f"B{index}", zone="B", cabinet="B", kind="buffer")
        for index in (1, 2)
    ]
    user = django_user_model.objects.create_user(username="parallel-operator")
    Membership.objects.create(station=station, user=user, role="operator")
    ready = Barrier(2, timeout=10)

    def submit(buffer):
        """Submit a competing command after both browser sessions are ready."""
        try:
            client = Client()
            client.force_login(user)
            ready.wait()
            response = client.post(
                "/api/v1/stations/parallel/actions/inbound.start",
                {"barcode": buffer.code, "slot_id": str(storage.id), "buffer_id": str(buffer.id)},
                content_type="application/json",
                HTTP_IDEMPOTENCY_KEY=str(uuid4()),
            )
            return response.status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as executor:
        assert sorted(executor.map(submit, buffers)) == [200, 409]
    assert Job.objects.filter(station=station).count() == 1
