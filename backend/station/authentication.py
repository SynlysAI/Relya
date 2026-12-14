"""验证工作台会话来自当前部署配置的登录入口。"""

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, get_user_model
from django.contrib.auth.backends import BaseBackend
from drf_spectacular.authentication import SessionScheme
from rest_framework.authentication import SessionAuthentication

PLANE_SESSION_BACKEND = "station.authentication.PlaneSessionBackend"


class PlaneSessionBackend(BaseBackend):
    """从 Django 会话加载当前 Plane 部署中启用的普通用户。"""

    def get_user(self, user_id):
        """复查本地账号状态和部署标识，使后台停用操作即时生效。"""
        if settings.RELYA_AUTH_MODE != "plane":
            return None
        return (
            get_user_model()
            .objects.select_related("plane_identity")
            .filter(
                pk=user_id,
                plane_identity__deployment_id=settings.PLANE_DEPLOYMENT_ID,
                is_active=True,
                is_staff=False,
                is_superuser=False,
            )
            .first()
        )


def workbench_user(request):
    """返回有权使用当前登录模式的用户。"""
    is_plane_session = request.session.get(BACKEND_SESSION_KEY) == PLANE_SESSION_BACKEND
    if is_plane_session != (settings.RELYA_AUTH_MODE == "plane"):
        return None
    return request.user if request.user.is_authenticated else None


class WorkbenchSessionAuthentication(SessionAuthentication):
    """让站点 API 和会话入口使用同一个认证边界。"""

    def authenticate(self, request):
        """仅对有效工作台会话运行框架自带的会话认证和 CSRF 校验。"""
        if workbench_user(request._request) is None:
            return None
        return super().authenticate(request)


class WorkbenchSessionScheme(SessionScheme):
    """在站点接口的 OpenAPI 描述中声明工作台会话 Cookie。"""

    target_class = WorkbenchSessionAuthentication
