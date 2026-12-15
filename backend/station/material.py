"""`plane-material.v1` 契约层：载荷构建、契约校验、模拟与正式投递。

依据 plane 仓库 `docs/contracts/research-workspace/plane-material.v1.md`（草案 v1.1，
2026-12-14）：站端只上报 OUT / RETURN / ADJUST 与库存快照，不上报 IN；事件以
`event_id` 幂等，同键异载荷返回 409，发生时间偏差超过 5 分钟返回 422。批次映射来自
`MaterialBinding`，未绑定的条码不猜测批次，事件保留待核对。
"""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
from uuid import uuid4

import httpx
from django.conf import settings
from django.utils import timezone

from .models import DeliveryReceipt, MaterialBinding, Outbox, Station

SCHEMA_VERSION = "plane-material.v1"
EVENT_TYPES = ("OUT", "RETURN", "ADJUST")
MAX_TIME_SKEW = timedelta(minutes=5)
PREFIX = "/api/research/workspaces/{workspace}/reagent-integrations/"


class ContractError(Exception):
    """上游按契约拒绝或暂时不可用；不可重试的错误直接进入待核对。"""

    def __init__(self, code, message, retryable=False, status=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status = status


class PlaneUnavailable(ContractError):
    """网络或服务暂不可用，按退避计划重试。"""

    def __init__(self, message="暂时无法连接 Plane 物料接口。"):
        super().__init__("plane_unavailable", message, retryable=True)


@dataclass(frozen=True)
class Receipt:
    """上游回执：接收时间、是否重放以及去敏后的响应。"""

    received_at: datetime
    replayed: bool = False
    response: dict = field(default_factory=dict)


def canonical(payload):
    """稳定序列化，用于幂等载荷比较。"""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(payload):
    return hashlib.sha256(canonical(payload).encode()).hexdigest()


def _require(payload, keys, code="reagent_invalid"):
    missing = [key for key in keys if payload.get(key) in (None, "", [])]
    if missing:
        raise ContractError(code, f"载荷缺少字段：{', '.join(missing)}。")


def _quantity(value):
    """契约示例使用六位小数的正数字符串。"""
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ContractError("reagent_invalid", f"数量 {value} 不是合法数值。") from None
    if amount <= 0:
        raise ContractError("reagent_invalid", "数量必须为正。")
    return f"{amount:.6f}"


def validate_event(payload):
    """按契约校验站端事件，站端事件不得包含 IN。"""
    _require(payload, ("event_id", "station_id", "occurred_at", "event_type", "lines"))
    if payload["event_type"] not in EVENT_TYPES:
        raise ContractError("reagent_invalid", f"event_type 不允许 {payload['event_type']}，站端不上报 IN。")
    for line in payload["lines"]:
        _require(line, ("lot_id", "quantity", "unit", "location_id"))
        _quantity(line["quantity"])
    source = payload.get("source") or {}
    if payload["event_type"] in ("OUT", "RETURN"):
        _require(source, ("withdrawal_id",))
    elif not source.get("note"):
        raise ContractError("reagent_invalid", "ADJUST 事件需要备注。")


def validate_snapshot(payload):
    _require(payload, ("snapshot_id", "station_id", "captured_at", "lines"))
    for line in payload["lines"]:
        _require(line, ("lot_id", "quantity", "unit"))
        _quantity(line["quantity"])


def require_binding(station: Station, simulated=False):
    """返回契约使用的站端与库位标识。

    站端绑定与库位由 Plane 管理员配置；正式投递缺失时不投递。模拟接收端用
    ``sim:`` 标识代替，以便未绑定的演示站也能走通契约。
    """
    if station.plane_station_id and station.plane_location_id:
        return station.plane_station_id, station.plane_location_id
    if simulated:
        return f"sim:{station.slug}", f"sim:{station.slug}"
    raise ContractError("reagent_station_unbound", f"{station.name} 尚未绑定 Plane 站端或库位。")


def bindings_for(station, event=None, simulated=False):
    """条码到批次的绑定。

    模拟接收端为尚未绑定的条码生成 ``sim:`` 批次以便演示走通契约；正式投递不传
    ``simulated``，未绑定条码按 ``reagent_lot_not_found`` 保留待核对。
    """
    bindings = {binding.barcode: binding for binding in station.bindings.all()}
    if simulated and event is not None:
        barcodes = (
            event.payload.get("barcodes", [])
            if event.kind == Outbox.Kind.SNAPSHOT
            else [event.payload.get("barcode")]
        )
        for barcode in barcodes:
            if barcode and barcode not in bindings:
                bindings[barcode] = MaterialBinding(
                    station=station, barcode=barcode, lot_id=f"sim:{barcode}", unit="EA", quantity=1
                )
    return bindings


def _bound_line(station, barcode, bindings, kind, location_id):
    binding = bindings.get(barcode)
    if binding is None:
        noun = "快照" if kind == Outbox.Kind.SNAPSHOT else "事件"
        raise ContractError(
            "reagent_lot_not_found",
            f"条码 {barcode} 尚未绑定 Plane 批次，{noun}保留待核对。",
        )
    return {
        "lot_id": binding.lot_id,
        "quantity": _quantity(binding.quantity),
        "unit": binding.unit,
        "location_id": location_id,
    }


def event_payload(event, bindings, simulated=False):
    """把站内事实转换为契约事件；OUT/RETURN 引用来源领用单。"""
    station = event.station
    station_id, location_id = require_binding(station, simulated)
    payload = event.payload
    body = {
        "event_id": str(event.pk),
        "station_id": station_id,
        "occurred_at": event.occurred_at.isoformat(),
        "event_type": event.kind,
        "source": {},
        "lines": [_bound_line(station, payload.get("barcode"), bindings, event.kind, location_id)],
    }
    if event.kind in (Outbox.Kind.OUT, Outbox.Kind.RETURN):
        body["source"] = {"withdrawal_id": payload.get("reference", "")}
    elif event.kind == Outbox.Kind.ADJUST:
        body["source"] = {"note": f"{payload.get('reason', 'stocktake')} · {payload.get('scope', '')}".strip(" ·")}
    validate_event(body)
    return body


def snapshot_payload(event, bindings, simulated=False):
    """整站快照按批次汇总；任一条码未绑定则整份暂停投递。"""
    station = event.station
    station_id, location_id = require_binding(station, simulated)
    totals = {}
    for barcode in event.payload.get("barcodes", []):
        line = _bound_line(station, barcode, bindings, Outbox.Kind.SNAPSHOT, location_id)
        key = (line["lot_id"], line["unit"])
        totals[key] = totals.get(key, Decimal(0)) + Decimal(line["quantity"])
    body = {
        "snapshot_id": str(event.pk),
        "station_id": station_id,
        "captured_at": event.occurred_at.isoformat(),
        "lines": [
            {"lot_id": lot_id, "quantity": f"{total:.6f}", "unit": unit}
            for (lot_id, unit), total in sorted(totals.items())
        ],
    }
    validate_snapshot(body)
    return body


class SimulatedSink:
    """本地模拟接收端：按契约校验载荷，用 DeliveryReceipt 记忆首次结果。"""

    mode = DeliveryReceipt.Mode.SIMULATED

    def deliver(self, event, payload):
        if event.kind == Outbox.Kind.SNAPSHOT:
            validate_snapshot(payload)
        else:
            validate_event(payload)
        receipt = DeliveryReceipt.objects.filter(event=event).first()
        if receipt is not None:
            if receipt.digest != digest(payload):
                code = "reagent_snapshot_conflict" if event.kind == Outbox.Kind.SNAPSHOT else "reagent_event_conflict"
                raise ContractError(code, "同一事件标识的载荷与首次投递不同。")
            return Receipt(receipt.received_at, replayed=True, response=receipt.response)
        if not event.station.sink_online:
            raise PlaneUnavailable("模拟上游离线。")
        return Receipt(timezone.now(), response=self._accept(event.kind, payload))

    @staticmethod
    def _accept(kind, payload):
        if kind == Outbox.Kind.SNAPSHOT:
            return {
                "schema_version": SCHEMA_VERSION,
                "snapshot_id": payload["snapshot_id"],
                "status": "PROCESSED",
                "replayed": False,
                "diff": {"has_diff": False, "items": []},
                "stocktake_id": None,
            }
        return {
            "schema_version": SCHEMA_VERSION,
            "event_id": payload["event_id"],
            "status": "PROCESSED",
            "replayed": False,
            "movement_ids": [str(uuid4())],
            "balances": [
                {"lot_id": line["lot_id"], "location_id": line["location_id"], "on_hand": "0.000000"}
                for line in payload["lines"]
            ],
        }

    def fetch_intents(self, station):
        """演示意图来自合成台账，不需要同步。"""
        return []


class PlaneSink:
    """正式投递：站端集成凭据调用 Plane 的 reagent-integrations 接口。"""

    mode = DeliveryReceipt.Mode.PLANE

    def __init__(self, base_url, workspace, token, timeout=10.0, transport=None):
        self.client = httpx.Client(
            base_url=base_url,
            timeout=timeout,
            transport=transport,
            trust_env=False,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        self.prefix = PREFIX.format(workspace=quote(workspace, safe=""))

    def _path(self, name):
        return f"{self.prefix}{name}/"

    def deliver(self, event, payload):
        if event.kind == Outbox.Kind.SNAPSHOT:
            validate_snapshot(payload)
            name = "snapshots"
        else:
            validate_event(payload)
            name = "events"
        try:
            response = self.client.post(
                self._path(name), json=payload, headers={"Idempotency-Key": str(event.pk)}
            )
        except httpx.HTTPError:
            raise PlaneUnavailable() from None
        return self._receipt(response, payload)

    def _receipt(self, response, payload):
        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError:
                raise ContractError("reagent_invalid", "上游回执不是合法 JSON。") from None
            expected = payload.get("event_id") or payload.get("snapshot_id")
            if data.get("schema_version") != SCHEMA_VERSION or data.get("event_id", data.get("snapshot_id")) != expected:
                raise ContractError("reagent_invalid", "上游回执的版本或事件标识不一致。")
            return Receipt(timezone.now(), replayed=bool(data.get("replayed")), response=data)
        code, message = "plane_rejected", f"Plane 拒绝了本次投递（HTTP {response.status_code}）。"
        try:
            body = response.json()
            code = body.get("error_code") or code
            message = body.get("message") or message
        except (ValueError, AttributeError):
            pass
        raise ContractError(
            code,
            message,
            retryable=response.status_code >= 500 or response.status_code == 429,
            status=response.status_code,
        )

    def fetch_intents(self, station):
        """读取交付到本站且已发放的领用单；只读，不构成执行授权。"""
        station_id, _ = require_binding(station)
        try:
            response = self.client.get(
                self._path("outbound-intents"), params={"station_id": station_id}
            )
        except httpx.HTTPError:
            raise PlaneUnavailable() from None
        if response.status_code != 200:
            raise ContractError("plane_rejected", f"读取出库意图失败（HTTP {response.status_code}）。", status=response.status_code)
        try:
            results = response.json()["results"]
        except (ValueError, KeyError, TypeError):
            raise ContractError("reagent_invalid", "出库意图响应缺少 results。") from None
        if not isinstance(results, list):
            raise ContractError("reagent_invalid", "出库意图响应的 results 不是列表。")
        return results

    def close(self):
        self.client.close()


_sink_cache = {}
_transport_override = None


def use_transport(transport):
    """测试注入 httpx 传输层以替换真实 Plane。"""
    global _transport_override
    _transport_override = transport
    _sink_cache.clear()


def current_sink():
    """按部署配置选择投递端；配置变更后重建正式客户端。"""
    if settings.RELYA_MATERIAL_SINK != "plane":
        return SimulatedSink()
    key = (settings.PLANE_MATERIAL_BASE_URL, settings.PLANE_MATERIAL_WORKSPACE, settings.PLANE_MATERIAL_TOKEN)
    sink = _sink_cache.get(key)
    if sink is None:
        sink = PlaneSink(
            settings.PLANE_MATERIAL_BASE_URL,
            settings.PLANE_MATERIAL_WORKSPACE,
            settings.PLANE_MATERIAL_TOKEN,
            transport=_transport_override,
        )
        _sink_cache.clear()
        _sink_cache[key] = sink
    return sink




def material_payload(event, bindings, simulated=False):
    """按事实类型选择契约载荷。"""
    if event.kind == Outbox.Kind.SNAPSHOT:
        return snapshot_payload(event, bindings, simulated)
    return event_payload(event, bindings, simulated)
