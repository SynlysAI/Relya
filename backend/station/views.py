"""Authenticated station API and CSRF-protected session entry points."""

import hashlib
import json
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import RequestDataTooBig, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.core.validators import validate_email
from django.db import DatabaseError, connection, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.http import require_http_methods, require_safe
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    PolymorphicProxySerializer,
    extend_schema,
    inline_serializer,
)
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .authentication import PLANE_SESSION_BACKEND, workbench_user
from .inputs import ACTION_SPECS, OPERATION, ScannedBarcode
from .models import ActionReceipt, Membership, Station
from .plane_auth import PlaneLoginError, authenticate_plane, resolve_plane_identity


@require_safe
def health(request):
    """Report the release version and whether the API can read its database."""
    payload = {"status": "ok", "version": settings.RELYA_VERSION}
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        payload["status"] = "unavailable"
        payload["checks"] = {"database": {"status": "error"}}
        return JsonResponse(payload, status=503)
    payload["checks"] = {"database": {"status": "ok"}}
    return JsonResponse(payload)


@never_cache
@ensure_csrf_cookie
@csrf_protect
@require_http_methods(["GET", "POST", "DELETE"])
def session(request):
    """Read, start, or end a first-party browser session."""
    plane_mode = settings.RELYA_AUTH_MODE == "plane"
    if request.method == "DELETE":
        if not plane_mode or workbench_user(request) is not None:
            logout(request)
        return HttpResponse(status=204)
    if request.method == "POST":
        try:
            body = json.loads(request.body)
        except (ValueError, RequestDataTooBig):
            body = None
        if plane_mode:
            return _plane_login(request, body)
        values = (
            [body.get(key) for key in ("username", "password")] if isinstance(body, dict) else []
        )
        if len(values) != 2 or any(
            not isinstance(value, str) or len(value) > 256 for value in values
        ):
            return JsonResponse(
                {"code": "invalid_input", "message": "请输入用户名和密码"}, status=400
            )
        user = authenticate(request, username=values[0], password=values[1])
        if user is None:
            return JsonResponse(
                {"code": "invalid_credentials", "message": "用户名或密码错误"}, status=403
            )
        login(request, user)
    return _session_response(workbench_user(request), plane_mode)


def _session_response(user, plane_mode):
    """返回当前登录入口和工作台需要的用户信息。"""
    data = {"authenticated": user is not None}
    if plane_mode:
        data["login_mode"] = "plane"
    if user is not None:
        data["username"] = user.get_username()
        if plane_mode:
            data["display_name"] = user.plane_identity.display_name or user.email
        elif user.is_staff:
            data["is_staff"] = True
    return JsonResponse(data)


def _plane_login(request, body):
    """校验 Plane 凭证并建立 24 小时的工作台会话。"""
    email = body.get("email") if isinstance(body, dict) else None
    password = body.get("password") if isinstance(body, dict) else None
    email = email.strip().lower() if isinstance(email, str) else ""
    try:
        if len(email) > 254 or not isinstance(password, str) or not 1 <= len(password) <= 256:
            raise ValidationError("Invalid credentials format")
        validate_email(email)
    except ValidationError:
        return JsonResponse(
            {"code": "invalid_input", "message": "请输入有效的 Plane 邮箱和密码。"}, status=400
        )
    try:
        user = resolve_plane_identity(authenticate_plane(email, password))
    except PlaneLoginError as exc:
        return JsonResponse({"code": exc.code, "message": str(exc)}, status=exc.status)
    login(request, user, backend=PLANE_SESSION_BACKEND)
    request.session.set_expiry(timedelta(hours=24))
    return _session_response(user, plane_mode=True)


class StationView(APIView):
    """Prevent shared or browser caches from storing station data."""

    def finalize_response(self, request, response, *args, **kwargs):
        result = super().finalize_response(request, response, *args, **kwargs)
        result["Cache-Control"] = "private, no-store"
        return result

    def handle_exception(self, exc):
        """Use the same error shape for framework and domain failures."""
        result = super().handle_exception(exc)
        if isinstance(result.data, dict) and "detail" in result.data:
            detail = result.data["detail"]
            code = getattr(detail, "code", "request_error")
            result.data = {"code": code, "message": str(detail)}
        return result


def station_role(user, station):
    """Return the authenticated user's role within a station."""
    if user.is_superuser:
        return "admin"
    return (
        Membership.objects.filter(user=user, station=station).values_list("role", flat=True).first()
    )


def station_queryset(user):
    """Limit station lookup and enumeration to the user's memberships."""
    queryset = Station.objects.all()
    if not user.is_superuser:
        queryset = queryset.filter(pk__in=Membership.objects.filter(user=user).values("station"))
    return queryset


class StationSummary(serializers.Serializer):
    id = serializers.SlugField()
    name = serializers.CharField()
    online = serializers.BooleanField()
    status = serializers.CharField()
    role = serializers.CharField()
    light_on = serializers.BooleanField(required=False)


class SlotState(serializers.Serializer):
    id = serializers.UUIDField()
    code = serializers.CharField()
    zone = serializers.CharField()
    cabinet = serializers.CharField()
    kind = serializers.ChoiceField(choices=("storage", "buffer"))
    status = serializers.ChoiceField(
        choices=("empty", "occupied", "reserved", "disabled", "unknown")
    )
    barcode = serializers.CharField(allow_null=True)
    device_id = serializers.CharField(allow_null=True)
    column = serializers.IntegerField(allow_null=True)
    row = serializers.IntegerField(allow_null=True)
    max_height_mm = serializers.IntegerField(allow_null=True)
    display_column = serializers.IntegerField(allow_null=True)
    display_row = serializers.IntegerField(allow_null=True)
    display_coordinate = serializers.CharField(allow_null=True)
    occupancy = serializers.ChoiceField(choices=("empty", "occupied", "unknown"))
    enabled = serializers.BooleanField()
    reserved_by = serializers.UUIDField(allow_null=True)
    allocatable = serializers.BooleanField()
    observed_at = serializers.DateTimeField(allow_null=True)


class StationProjection(serializers.Serializer):
    station = StationSummary()
    slots = SlotState(many=True)
    jobs = serializers.ListField(child=serializers.DictField())
    alarms = serializers.ListField(child=serializers.DictField())
    audit = serializers.ListField(child=serializers.DictField())
    outbox = serializers.ListField(child=serializers.DictField())
    schedules = serializers.ListField(child=serializers.DictField())
    intents = serializers.ListField(child=serializers.DictField())
    todos = serializers.ListField(child=serializers.DictField())
    simulator = serializers.DictField(child=serializers.BooleanField())


class StationList(StationView):
    @extend_schema(
        responses=inline_serializer("StationList", {"stations": StationSummary(many=True)})
    )
    def get(self, request):
        """List stations accessible to the current operator."""
        rows = [
            services.station_summary(station) | {"role": station_role(request.user, station)}
            for station in station_queryset(request.user).order_by("slug")
        ]
        return Response({"stations": rows})


class StationState(StationView):
    @extend_schema(responses=StationProjection)
    def get(self, request, slug):
        """Read the operational projection, pending decisions, and recent history."""
        station = get_object_or_404(station_queryset(request.user), slug=slug)
        state = services.station_state(station)
        state["station"]["role"] = station_role(request.user, station)
        return Response(state)


class ReturnSource(StationView):
    @extend_schema(
        parameters=[ScannedBarcode],
        responses={
            200: inline_serializer("ReturnSource", {
                "job_id": serializers.UUIDField(),
                "line_id": serializers.UUIDField(),
                "reference": serializers.CharField(),
                "slot_code": serializers.CharField(),
            }),
            400: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT,
        },
    )
    def get(self, request, slug):
        """Look up the original outbound line for the scanned return barcode."""
        station = get_object_or_404(station_queryset(request.user), slug=slug)
        if station_role(request.user, station) not in OPERATION:
            return Response({"code": "forbidden", "message": "无权核对退回来源"}, status=403)
        form = ScannedBarcode(data=request.query_params)
        if not form.is_valid():
            return Response({"code": "invalid_input", "message": "请检查扫码条码"}, status=400)
        try:
            return Response(services.return_source(station, form.validated_data["barcode"]))
        except services.DomainError as error:
            return Response({"code": error.code, "message": error.message}, status=error.status)


RECORD_PARAMETERS = [
    OpenApiParameter("kind", str, required=False, enum=list(services.RECORD_KINDS)),
    OpenApiParameter("page", int, required=False),
    OpenApiParameter("page_size", int, required=False),
    OpenApiParameter("since", str, required=False, description="ISO 时间，起点"),
    OpenApiParameter("until", str, required=False, description="ISO 时间，终点"),
    OpenApiParameter("severity", str, required=False),
    OpenApiParameter("status", str, required=False),
    OpenApiParameter("action", str, required=False),
    OpenApiParameter("actor", str, required=False),
    OpenApiParameter("job_kind", str, required=False),
    OpenApiParameter("reference", str, required=False),
    OpenApiParameter("barcode", str, required=False),
]


class StationRecords(StationView):
    @extend_schema(parameters=RECORD_PARAMETERS, responses=OpenApiTypes.OBJECT)
    def get(self, request, slug):
        """Page through alarms, audit entries or job history with filters."""
        station = get_object_or_404(station_queryset(request.user), slug=slug)
        try:
            return Response(services.records(station, request.query_params.dict()))
        except services.DomainError as error:
            return Response({"code": error.code, "message": error.message}, status=error.status)


class StationTrace(StationView):
    @extend_schema(
        parameters=[ScannedBarcode],
        responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
    )
    def get(self, request, slug):
        """Assemble the station timeline for one material barcode."""
        station = get_object_or_404(station_queryset(request.user), slug=slug)
        form = ScannedBarcode(data=request.query_params)
        if not form.is_valid():
            return Response({"code": "invalid_input", "message": "请输入要追溯的条码"}, status=400)
        try:
            return Response(services.trace(station, form.validated_data["barcode"]))
        except services.DomainError as error:
            return Response({"code": error.code, "message": error.message}, status=error.status)


class StationAction(StationView):
    @extend_schema(
        parameters=[
            OpenApiParameter("Idempotency-Key", UUID, OpenApiParameter.HEADER, required=True),
            OpenApiParameter(
                "action", str, OpenApiParameter.PATH, required=True, enum=list(ACTION_SPECS)
            ),
        ],
        request=PolymorphicProxySerializer(
            component_name="StationActionInput",
            serializers={
                serializer.__name__: serializer for serializer, _roles in ACTION_SPECS.values()
            },
            resource_type_field_name=None,
        ),
        responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT, 409: OpenApiTypes.OBJECT},
    )
    @transaction.atomic
    def post(self, request, slug, action):
        """Apply a validated action once per authenticated station and replay key."""
        station = get_object_or_404(station_queryset(request.user).select_for_update(), slug=slug)
        spec = ACTION_SPECS.get(action)
        if spec is None:
            return Response({"code": "action_not_found", "message": "未知作业操作"}, status=404)
        serializer_class, roles = spec
        if station_role(request.user, station) not in roles:
            return Response({"code": "forbidden", "message": "无权执行此操作"}, status=403)
        try:
            key = UUID(request.headers.get("Idempotency-Key", ""))
        except ValueError:
            return Response({"code": "invalid_key", "message": "请提供有效的幂等键"}, status=400)
        form = serializer_class(data=request.data)
        if not form.is_valid():
            return Response(
                {"code": "invalid_input", "message": "请检查提交的数据", "fields": form.errors},
                status=400,
            )
        canonical = json.dumps(
            [action, form.validated_data],
            cls=DjangoJSONEncoder,
            separators=(",", ":"),
            sort_keys=True,
        )
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        receipt = ActionReceipt.objects.filter(station=station, user=request.user, key=key).first()
        if receipt:
            if receipt.digest != digest:
                return Response(
                    {"code": "idempotency_conflict", "message": "幂等键已用于不同操作"}, status=409
                )
            return Response(receipt.response)
        try:
            with transaction.atomic():
                data = services.perform(station, request.user, action, form.validated_data)
        except services.DomainError as error:
            return Response({"code": error.code, "message": error.message}, status=error.status)
        ActionReceipt.objects.create(
            station=station, user=request.user, key=key, digest=digest, response=data
        )
        return Response(data)
