"""沿用 Plane 的密码登录流程，并将确认过的身份关联到本地用户。"""

from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction

from .models import PlaneIdentity

LOGIN_TIMEOUT = 10.0
SESSION_COOKIE_NAMES = {"session-id", "sessionid"}


class PlaneLoginError(Exception):
    """工作台可以安全返回给浏览器的登录失败。"""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class PlaneProfile:
    """从 Plane 的当前用户接口验证过的身份资料。"""

    user_id: UUID
    email: str
    display_name: str


def _invalid_credentials():
    """对未知账号、错误密码和停用账号使用同一提示。"""
    return PlaneLoginError(401, "invalid_credentials", "Plane 邮箱或密码错误。")


def _upstream_error():
    """隐藏上游细节并允许用户重试。"""
    return PlaneLoginError(502, "plane_unavailable", "暂时无法连接 Plane 登录服务，请稍后重试。")


def _rate_limit_error():
    """提示 Plane 登录尝试已达到上限。"""
    return PlaneLoginError(429, "plane_rate_limited", "Plane 登录尝试过于频繁，请稍后重试。")


def _profile(response):
    """校验 Plane 的当前用户响应。"""
    if response.status_code != 200:
        raise _upstream_error()
    try:
        payload = response.json()
        user_id = UUID(payload["id"])
        email = payload["email"].strip()
        validate_email(email)
        active = payload["is_active"]
        if len(email) > 254 or not isinstance(active, bool):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError, ValidationError):
        raise _upstream_error() from None
    if not active:
        raise _invalid_credentials()
    name = payload.get("display_name")
    return PlaneProfile(user_id, email, (name.strip() if isinstance(name, str) else "")[:150])


def authenticate_plane(email, password):
    """从 Plane 换取临时会话并读取身份，Cookie 仅在本次请求中使用。"""
    origin = settings.PLANE_AUTH_BASE_URL
    try:
        with httpx.Client(
            base_url=origin, timeout=LOGIN_TIMEOUT, follow_redirects=False, trust_env=False
        ) as client:
            csrf = client.get("/auth/get-csrf-token/")
            if csrf.status_code == 429:
                raise _rate_limit_error()
            if csrf.status_code != 200:
                raise _upstream_error()
            csrf_payload = csrf.json()
            token = csrf_payload.get("csrf_token") if isinstance(csrf_payload, dict) else None
            if not isinstance(token, str) or not token.isascii() or not token.isalnum():
                raise _upstream_error()

            signed_in = client.post(
                "/auth/sign-in/",
                data={"email": email, "password": password},
                headers={"X-CSRFToken": token, "Referer": f"{origin}/"},
            )
            if signed_in.status_code == 429:
                raise _rate_limit_error()
            location = signed_in.headers.get("location")
            if signed_in.status_code not in {302, 303} or not location:
                raise _upstream_error()
            errors = parse_qs(urlsplit(location).query, keep_blank_values=True).get("error_code")
            if errors:
                code = errors[0]
                if code == "5900":
                    raise _rate_limit_error()
                if code == "5000":
                    raise PlaneLoginError(503, "plane_unavailable", "Plane 登录服务尚未初始化。")
                if code == "5018":
                    raise PlaneLoginError(403, "plane_password_disabled", "Plane 已禁用密码登录。")
                raise _invalid_credentials()
            if not any(
                cookie.name in SESSION_COOKIE_NAMES and cookie.value
                for cookie in signed_in.cookies.jar
            ):
                raise _upstream_error()
            return _profile(client.get("/api/users/me/"))
    except (httpx.HTTPError, ValueError):
        raise _upstream_error() from None


@transaction.atomic
def resolve_plane_identity(profile):
    """复用稳定身份，首次登录时原子创建无本地密码的用户。"""
    identity, created = PlaneIdentity.objects.select_for_update().get_or_create(
        deployment_id=settings.PLANE_DEPLOYMENT_ID,
        plane_user_id=profile.user_id,
        defaults={
            "display_name": profile.display_name,
            "user": lambda: get_user_model().objects.create_user(
                username=f"plane_{uuid4().hex}", email=profile.email
            ),
        },
    )
    user = identity.user
    if not user.is_active or user.is_staff or user.is_superuser:
        raise PlaneLoginError(403, "relya_account_disabled", "该账号无法访问 Relya，请联系管理员。")
    if not created and user.email != profile.email:
        user.email = profile.email
        user.save(update_fields=["email"])
    if identity.display_name != profile.display_name:
        identity.display_name = profile.display_name
        identity.save(update_fields=["display_name"])
    return user
