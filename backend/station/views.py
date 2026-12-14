"""Authenticated station API and CSRF-protected session entry points."""

import hashlib
import json
from uuid import UUID

from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import RequestDataTooBig
from django.core.serializers.json import DjangoJSONEncoder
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
from .inputs import ACTION_SPECS
from .models import ActionReceipt, Membership, Station


@require_safe
def health(request):
    """Report whether the API can read its database."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})


@never_cache
@ensure_csrf_cookie
@csrf_protect
@require_http_methods(["GET", "POST", "DELETE"])
def session(request):
    """Read, start, or end a first-party browser session."""
    if request.method == "DELETE":
        logout(request)
        return HttpResponse(status=204)
    if request.method == "POST":
        try:
            body = json.loads(request.body)
        except (ValueError, RequestDataTooBig):
            body = None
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
    if not request.user.is_authenticated:
        return JsonResponse({"authenticated": False})
    data = {"authenticated": True, "username": request.user.get_username()}
    if request.user.is_staff:
        data["is_staff"] = True
    return JsonResponse(data)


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


class StationProjection(serializers.Serializer):
    station = StationSummary()
    slots = SlotState(many=True)
    jobs = serializers.ListField(child=serializers.DictField())
    alarms = serializers.ListField(child=serializers.DictField())
    audit = serializers.ListField(child=serializers.DictField())
    outbox = serializers.ListField(child=serializers.DictField())
    schedules = serializers.ListField(child=serializers.DictField())
    intents = serializers.ListField(child=serializers.DictField())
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
