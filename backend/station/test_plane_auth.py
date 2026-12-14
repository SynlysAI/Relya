"""验证 Plane 登录协议、身份映射和站点授权。"""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Barrier
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import pytest
from django.db import connection, connections
from django.test import Client

from . import plane_auth
from .models import Membership, PlaneIdentity, Station


@pytest.fixture
def plane(settings, monkeypatch):
    """提供遵循 Plane Cookie 和 CSRF 协议的本地 HTTP 模拟。"""
    settings.RELYA_AUTH_MODE = "plane"
    settings.PLANE_AUTH_BASE_URL = "https://plane.example.test"
    settings.PLANE_DEPLOYMENT_ID = "test-instance"
    profile = {
        "id": str(uuid4()),
        "display_name": "测试操作员",
        "email": "operator@example.test",
        "is_active": True,
    }
    upstream = {"profile": profile, "error": None, "session_cookie": "session-id", "paths": []}

    def respond(request):
        """验证请求仅发往固定 Plane 站点，并返回该步骤的响应。"""
        path = request.url.path
        upstream["paths"].append(path)
        assert request.url.host == "plane.example.test"
        if path == "/auth/get-csrf-token/":
            assert "cookie" not in request.headers
            return httpx.Response(
                200,
                json={"csrf_token": "formToken"},
                headers={"Set-Cookie": "csrftoken=csrfSecret; Path=/; Secure"},
            )
        if path == "/auth/sign-in/":
            assert request.method == "POST"
            assert request.headers["referer"] == "https://plane.example.test/"
            assert request.headers["x-csrftoken"] == "formToken"
            assert request.headers["cookie"] == "csrftoken=csrfSecret"
            assert parse_qs(request.content.decode()) == {
                "email": ["operator@example.test"],
                "password": ["test + secret"],
            }
            if upstream["error"] == "timeout":
                raise httpx.ReadTimeout("simulated failure", request=request)
            redirect = "https://other.example.test/"
            if upstream["error"]:
                return httpx.Response(
                    302, headers={"Location": f"{redirect}?error_code={upstream['error']}"}
                )
            headers = {"Location": redirect}
            if upstream["session_cookie"]:
                headers["Set-Cookie"] = (
                    f"{upstream['session_cookie']}=upstreamSecret; Path=/; Secure; HttpOnly"
                )
            return httpx.Response(302, headers=headers)
        assert path == "/api/users/me/"
        assert f"{upstream['session_cookie']}=upstreamSecret" in request.headers["cookie"]
        return httpx.Response(200, json=upstream["profile"])

    monkeypatch.setattr(
        plane_auth.httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(respond))
    )
    return upstream


def _sign_in(client):
    """通过会话端点登录，并提交浏览器获得的 CSRF Cookie。"""
    client.get("/api/v1/session")
    return client.post(
        "/api/v1/session",
        {"email": " Operator@Example.test ", "password": "test + secret"},
        content_type="application/json",
        HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value,
    )


@pytest.mark.django_db
def test_plane_login_preserves_station_memberships(plane, django_user_model):
    """同邮箱本地账号保持独立，Plane 用户资料更新时保留其站点权限。"""
    django_user_model.objects.create_superuser(username="local", email=plane["profile"]["email"])
    station = Station.objects.create(slug="one", name="One")
    Station.objects.create(slug="two", name="Two")
    client = Client(enforce_csrf_checks=True)
    first = _sign_in(client)
    identity = PlaneIdentity.objects.select_related("user").get()
    assert first.status_code == 200
    assert first.json() == {
        "authenticated": True,
        "login_mode": "plane",
        "display_name": "测试操作员",
        "username": identity.user.username,
    }
    assert first.cookies["sessionid"].value != "upstreamSecret"
    assert 86390 <= client.session.get_expiry_age() <= 86400
    assert not identity.user.has_usable_password()
    assert not identity.user.is_staff
    assert client.get("/admin/").status_code == 302
    assert client.get("/api/v1/stations").json() == {"stations": []}
    assert client.get("/api/v1/stations/one/state").status_code == 404

    Membership.objects.create(user=identity.user, station=station, role=Membership.Role.VIEWER)
    assert [row["id"] for row in client.get("/api/v1/stations").json()["stations"]] == ["one"]
    assert client.get("/api/v1/stations/two/state").status_code == 404
    token = client.cookies["csrftoken"].value
    assert (
        client.post(
            "/api/v1/stations/one/actions/control",
            {"command": "light_on"},
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        ).status_code
        == 403
    )
    assert client.delete("/api/v1/session", HTTP_X_CSRFTOKEN=token).status_code == 204
    assert client.get("/api/v1/stations").status_code == 403

    plane["session_cookie"] = "sessionid"
    plane["profile"].update(email="changed@example.test", display_name="新显示名")
    assert _sign_in(client).json()["display_name"] == "新显示名"
    assert PlaneIdentity.objects.count() == 1
    identity.user.refresh_from_db()
    assert identity.user.email == "changed@example.test"
    assert client.get("/api/v1/stations/one/state").status_code == 200

    django_user_model.objects.filter(pk=identity.user_id).update(is_active=False)
    assert client.get("/api/v1/session").json()["authenticated"] is False
    assert client.get("/api/v1/stations").status_code == 403
    assert _sign_in(client).json()["code"] == "relya_account_disabled"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("upstream_code", "status", "code"),
    [
        ("5019", 401, "invalid_credentials"),
        ("5020", 401, "invalid_credentials"),
        ("5900", 429, "plane_rate_limited"),
        ("5018", 403, "plane_password_disabled"),
        ("5000", 503, "plane_unavailable"),
        ("timeout", 502, "plane_unavailable"),
    ],
)
def test_plane_failure_does_not_create_session(plane, upstream_code, status, code):
    """上游错误保留对应的响应语义且不产生本地身份。"""
    plane["error"] = upstream_code
    client = Client(enforce_csrf_checks=True)
    response = _sign_in(client)
    assert response.status_code == status
    assert response.json()["code"] == code
    assert client.get("/api/v1/session").json()["authenticated"] is False
    assert not PlaneIdentity.objects.exists()
    assert plane["paths"] == ["/auth/get-csrf-token/", "/auth/sign-in/"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("invalid_state", "status"),
    [
        ({"session_cookie": ""}, 502),
        ({"profile": {"id": "not-a-uuid"}}, 502),
        ({"profile": {"is_active": False}}, 401),
    ],
)
def test_plane_requires_verified_identity(plane, invalid_state, status):
    """重定向成功但没有有效 Cookie 或用户资料时拒绝创建身份。"""
    if "profile" in invalid_state:
        plane["profile"].update(invalid_state["profile"])
    else:
        plane.update(invalid_state)
    assert _sign_in(Client()).status_code == status
    assert not PlaneIdentity.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_plane_logins_create_one_identity(plane, django_user_model):
    """并发首次登录共享一个本地用户，并回滚唯一约束冲突中的临时用户。"""
    if connection.vendor != "postgresql":
        pytest.skip("concurrent writes require PostgreSQL")
    ready = Barrier(2, timeout=10)

    def sign_in(_):
        """让两个独立数据库连接同时完成首次登录。"""
        try:
            ready.wait()
            response = _sign_in(Client())
            assert response.status_code == 200
            return response.json()["username"]
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as executor:
        assert len(set(executor.map(sign_in, range(2)))) == 1
    assert PlaneIdentity.objects.count() == django_user_model.objects.count() == 1
