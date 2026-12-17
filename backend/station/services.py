from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone

from . import material
from .inputs import ACTION_SPECS
from .models import (
    Alarm,
    Audit,
    CountSchedule,
    DeliveryReceipt,
    Intent,
    Job,
    JobLine,
    Observation,
    Outbox,
    Slot,
    Station,
    Todo,
)
from .simulator import Simulator
from .topology import DEMO_GROUPS, demo_position

ACTIVE = (
    Job.Status.PENDING,
    Job.Status.AWAITING_CONFIRMATION,
    Job.Status.RUNNING,
    Job.Status.AWAITING_REVIEW,
)
OUTBOX_LIMIT = 5


class DomainError(Exception):
    """可呈现给站点操作员的领域错误。"""

    def __init__(self, code, message, status=409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _lookup(query, pk, label):
    """获取已限定站点或作业的数据。"""
    instance = query.filter(pk=pk).first()
    if instance is None:
        raise DomainError("NOT_FOUND", f"{label}不存在。", 404)
    return instance


def _audit(station, action, detail, actor=None):
    """记录领域动作与操作者。"""
    Audit.objects.create(
        station=station,
        action=action,
        detail=str(detail),
        actor=_actor_name(actor),
    )


def _actor_name(actor):
    """返回审计和复核记录使用的操作者名称。"""
    return actor.get_username() if actor else "system"


def _alarm(station, code, message, job=None, severity="medium"):
    """记录需要关注的站点异常。"""
    return Alarm.objects.create(
        station=station, code=code, message=message, severity=severity, job=job
    )


def _require_status(job, *expected):
    """拒绝不适用于当前阶段的动作。"""
    if job.status not in expected:
        raise DomainError("INVALID_STATE", "当前作业阶段不允许该操作。")


def _require_ready(station, *, allow_paused=False):
    """检查站点是否允许物理作业。"""
    if not station.online:
        raise DomainError("STATION_OFFLINE", "站点离线。")
    if station.status != "ready" and not (allow_paused and station.status == "paused"):
        raise DomainError("STATION_UNAVAILABLE", "站点暂停或已停止。")


def _set_job(job, status):
    """保存作业阶段。"""
    job.status = status
    job.save(update_fields=["status"])


def _reserve(job, *slots):
    """将一组已验证的库位预留给同一作业。"""
    Slot.objects.filter(pk__in=[slot.pk for slot in slots]).update(reserved_by=job)


def _finish(job, status):
    """终止或完成作业并释放预留，保留实际占用。"""
    _set_job(job, status)
    job.lines.filter(status__in=ACTIVE).update(status=status)
    job.station.slots.filter(reserved_by=job).update(reserved_by=None)


def _job(station, payload, *kinds):
    """查找站点作业并验证作业类型。"""
    jobs = station.jobs.all()
    if kinds:
        jobs = jobs.filter(kind__in=kinds)
    return _lookup(jobs, payload["job_id"], "作业")


def _available(slot):
    """验证库位状态允许被预留。"""
    if not slot.enabled or slot.unknown or slot.reserved_by_id:
        raise DomainError("SLOT_UNAVAILABLE", "所选库位当前无法使用。")


def _move(source, destination, barcode):
    """在同一事务内记录已由模拟器完成的移动。"""
    if source.barcode != barcode or destination.barcode is not None:
        raise DomainError("PHYSICAL_MISMATCH", "当前位置与作业记录不一致。")
    source.barcode = None
    source.save(update_fields=["barcode"])
    destination.barcode = barcode
    destination.save(update_fields=["barcode"])


_SCHEDULE_RESULT_FIELDS = ["last_attempt_at", "last_result", "last_detail", "last_job"]
TODO_PRIORITY = {
    Todo.Kind.PICKUP: Todo.Priority.MEDIUM,
    Todo.Kind.REVIEW: Todo.Priority.HIGH,
    Todo.Kind.STOCKTAKE: Todo.Priority.MEDIUM,
}
TODO_LINKS = {
    Todo.Kind.PICKUP: {"label": "查看交接", "to": "outbound"},
    Todo.Kind.REVIEW: {"label": "去盘点", "to": "stocktake"},
    Todo.Kind.STOCKTAKE: {"label": "查看差异", "to": "stocktake"},
}


def _open_todo(station, job, line, kind, message):
    """按作业行或作业去重创建人工待办，重复回报不产生第二条。"""
    todo, _ = Todo.objects.get_or_create(
        station=station,
        job=job,
        line=line,
        kind=kind,
        defaults={"message": message[:240], "priority": TODO_PRIORITY[kind]},
    )
    return todo


def _close_todo(line, kind, decision, actor):
    """关闭作业行待办并记录决策与操作者，重复关闭保持首次结果。"""
    Todo.objects.filter(line=line, kind=kind, status=Todo.Status.OPEN).update(
        status=Todo.Status.DONE,
        decision=decision,
        resolved_by=_actor_name(actor),
        resolved_at=timezone.now(),
    )


def _close_job_todo(job, kind, decision, actor):
    """关闭作业级待办，重复关闭保持首次结果。"""
    Todo.objects.filter(job=job, line__isnull=True, kind=kind, status=Todo.Status.OPEN).update(
        status=Todo.Status.DONE,
        decision=decision,
        resolved_by=_actor_name(actor),
        resolved_at=timezone.now(),
    )


def _last_known(line):
    """返回最后已知位置：设备回报到达后是交接位，否则是来源位。"""
    slot = line.buffer if line.arrived_at and line.buffer_id else line.slot
    return {"slot_id": str(slot.pk), "code": slot.code, "unknown": slot.unknown}


def _line_position_known(line):
    """在途物料的来源位和交接位都已核实时才算位置明确。"""
    candidates = [line.slot] + ([line.buffer] if line.buffer_id else [])
    return not any(slot.unknown for slot in candidates)


def _resolve_position_todos(station, actor):
    """盘点核对来源位与交接位后关闭位置核对待办。"""
    todos = Todo.objects.filter(
        station=station, kind=Todo.Kind.REVIEW, status=Todo.Status.OPEN
    ).select_related("line__slot", "line__buffer")
    for todo in todos:
        if _line_position_known(todo.line):
            todo.status = Todo.Status.DONE
            todo.decision = "observed"
            todo.resolved_by = _actor_name(actor)
            todo.resolved_at = timezone.now()
            todo.save(update_fields=["status", "decision", "resolved_by", "resolved_at"])


def _todo_actions(todo):
    """返回服务端支持的待办决策及权限，前端只呈现不推断。"""
    if todo.status != Todo.Status.OPEN:
        return []
    if todo.kind == Todo.Kind.PICKUP:
        return [
            {
                "name": "outbound.confirm",
                "label": "确认取走",
                "args": {"job_id": str(todo.job_id), "line_id": str(todo.line_id)},
                "roles": list(ACTION_SPECS["outbound.confirm"][1]),
            },
            {
                "name": "outbound.terminate",
                "label": "终止交接",
                "args": {"job_id": str(todo.job_id)},
                "roles": list(ACTION_SPECS["outbound.terminate"][1]),
            },
        ]
    return []


def _serialize_todo(todo):
    """返回待办、服务端决策及其关闭结果。"""
    remaining = None
    if todo.kind == Todo.Kind.STOCKTAKE:
        remaining = sum(
            1 for row in todo.job.observations.all() if _is_difference(row) and not row.decision
        )
    return {
        "id": str(todo.pk),
        "kind": todo.kind,
        "status": todo.status,
        "priority": todo.priority,
        "message": todo.message,
        "job_id": str(todo.job_id),
        "line_id": str(todo.line_id) if todo.line_id else None,
        "barcode": todo.line.barcode if todo.line_id else None,
        "reference": todo.job.reference,
        "scope": todo.job.scope,
        "remaining": remaining,
        "link": TODO_LINKS.get(todo.kind),
        "actions": _todo_actions(todo),
        "decision": todo.decision,
        "resolved_by": todo.resolved_by,
        "resolved_at": todo.resolved_at.isoformat() if todo.resolved_at else None,
        "created_at": todo.created_at.isoformat(),
    }


def _serialize_slot(slot):
    """返回站端库位视图。"""
    status = "empty"
    if slot.barcode:
        status = "occupied"
    if slot.reserved_by_id:
        status = "reserved"
    if not slot.enabled:
        status = "disabled"
    if slot.unknown:
        status = "unknown"
    observed_at = slot.observed_at
    return {
        "id": str(slot.pk),
        "code": slot.code,
        "zone": slot.zone,
        "cabinet": slot.cabinet,
        "kind": slot.kind,
        "status": status,
        "barcode": slot.barcode,
        "device_id": slot.device_id,
        "column": slot.column,
        "row": slot.row,
        "max_height_mm": slot.max_height_mm,
        "display_column": slot.display_column,
        "display_row": slot.display_row,
        "display_coordinate": (
            f"C{slot.display_column:02}-R{slot.display_row:02}" if slot.display_column else None
        ),
        "occupancy": "unknown" if slot.unknown else "empty" if slot.barcode is None else "occupied",
        "enabled": slot.enabled,
        "reserved_by": str(slot.reserved_by_id) if slot.reserved_by_id else None,
        "allocatable": status == "empty" and slot.barcode is None,
        "observed_at": observed_at.isoformat() if observed_at else None,
    }


def _slot_projection(station):
    latest = Observation.objects.filter(
        slot_id=OuterRef("pk"), job__station=station, recorded=True, observed_at__isnull=False,
    ).order_by("-observed_at")
    return station.slots.annotate(observed_at=Subquery(latest.values("observed_at")[:1]))


def _serialize_job(job):
    """返回作业、单件进度和盘点观察。"""
    if "lines" in getattr(job, "_prefetched_objects_cache", {}):
        lines = job.lines.all()
    else:
        lines = job.lines.select_related("slot", "buffer", "source_line__job", "source_line__slot")
    data = {
        "id": str(job.pk),
        "kind": job.kind,
        "status": job.status,
        "reference": job.reference,
        "created_at": job.created_at.isoformat(),
        "lines": [
            {
                "id": str(line.pk),
                "barcode": line.barcode,
                "status": line.status,
                "slot_id": str(line.slot_id),
                "buffer_id": str(line.buffer_id) if line.buffer_id else None,
                "arrived_at": line.arrived_at.isoformat() if line.arrived_at else None,
                "last_known": _last_known(line),
                "return_source": (
                    _serialize_return_source(line.source_line) if line.source_line_id else None
                ),
            }
            for line in lines
        ],
    }
    if job.kind == Job.Kind.STOCKTAKE:
        observations = list(job.observations.select_related("slot").order_by("slot__code"))
        data["scope"] = job.scope
        data["observations"] = [
            {
                "slot_id": str(row.slot_id),
                "code": row.slot.code,
                "recorded": row.recorded,
                "barcode": row.observed,
                "read_failed": row.read_failed,
            }
            for row in observations
        ]
        data["differences"] = [
            {
                "slot_id": str(row.slot_id),
                "code": row.slot.code,
                "expected": row.expected,
                "observed": row.observed,
                "kind": _difference_kind(row),
                "read_failed": row.read_failed,
                "decision": row.decision,
                "reason": row.reason,
                "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
                "reviewed_by": row.reviewed_by,
            }
            for row in observations
            if _is_difference(row)
        ]
    # 作业没有独立的更新时间戳，最近变更取创建、设备到达、观测与复核中最晚的时间。
    changes = [job.created_at]
    changes += [line.arrived_at for line in lines if line.arrived_at]
    if job.kind == Job.Kind.STOCKTAKE:
        changes += [row.observed_at for row in observations if row.observed_at]
        changes += [row.reviewed_at for row in observations if row.reviewed_at]
    data["updated_at"] = max(changes).isoformat()
    return data


def _is_difference(row):
    """读取失败或实盘与账面不一致的观测才需要复核。"""
    return row.recorded and (row.read_failed or row.expected != row.observed)


def _difference_kind(row):
    """区分补录、清除、条码修正和读取失败。"""
    if row.read_failed:
        return "read_failed"
    if row.expected is None:
        return "extra"
    if row.observed is None:
        return "missing"
    return "mismatch"


ALARM_GUIDANCE = {
    "STATION_OFFLINE": "设备连接已断开：停止新派发，核对在途任务与交接位后再恢复。",
    "HANDOFF_UNCERTAIN": "物料位置不明：按待办盘点来源位与交接位，核实后再续作或终止。",
    "JOB_TIMEOUT": "作业超时：检查实际库位与设备状态，必要时终止交接并盘点。",
    "AUTHORIZATION_DENIED": "执行平台拒绝出库：核对领用授权，不要重复提交。",
    "DELIVERY_FAILED": "上游投递连续失败：核对同步服务后补传，补传只处理一次。",
    "SCOPE_BUSY": "盘点范围内有活动作业：等待作业完成后再盘点。",
    "DUPLICATE_BARCODE": "同一条码出现在多个位置：核对后重录，不要按空位清账。",
    "reagent_lot_not_found": "条码尚未绑定 Plane 批次：在批次绑定中登记后补传，不要猜测批次。",
    "reagent_event_conflict": "同一事件标识的载荷与 Plane 首次收到的不一致：核对事实后与 Plane 管理员确认，不要重复补传。",
    "reagent_snapshot_conflict": "同一快照标识的载荷与 Plane 首次收到的不一致：核对盘点记录后与 Plane 管理员确认。",
    "reagent_event_time_skew": "事件时间与接收时间偏差超过 5 分钟：核对站端时钟后补传。",
    "reagent_station_unbound": "站点尚未绑定 Plane 站端或库位：由试剂管理员完成绑定后补传。",
    "reagent_withdrawal_state": "来源领用单不是已发放状态：与库管员核对领用单后处理，不要重复提交。",
    "reagent_stock_insufficient": "Plane 站端余额不足：核对交付与出库记录后与库管员确认。",
    "plane_unavailable": "Plane 物料接口暂不可用：事实已保存在站端，恢复后按退避计划自动补传。",
    "INTENT_LOT_UNMAPPED": "领用单含未绑定批次的行：登记批次绑定后再同步领用单，未绑定行保留待核对。",
    "INTENT_REVOKED": "Plane 已撤销或完成该领用单：停止派发未完成物料，已取走的记录保留。",
}


def _alarm_guidance(code):
    """按原始码给出处置指引，未登记的码独立提示。"""
    if code in ALARM_GUIDANCE:
        return ALARM_GUIDANCE[code]
    if code.startswith(("SLOT_", "BUFFER_", "PHYSICAL_", "RETURN_")):
        return "库位或作业状态已变化：核对实际占用与作业记录后重试。"
    return "未登记的原始码：请核对设备文档，记录诊断并反馈。"


def _alarm_actions(alarm):
    """返回报警当前可用的人工决策及权限。"""
    if alarm.status != "open":
        return []
    roles = list(ACTION_SPECS["alarm.resolve"][1])
    return [
        {
            "name": "alarm.resolve",
            "label": "确认告警",
            "args": {"alarm_id": str(alarm.pk), "decision": "acknowledge"},
            "roles": roles,
        },
        {
            "name": "alarm.resolve",
            "label": "终止告警",
            "args": {"alarm_id": str(alarm.pk), "decision": "terminate"},
            "roles": roles,
        },
    ]


def _serialize_alarm(alarm):
    """返回报警状态、处置指引、关联作业及服务端决策。"""
    return {
        "id": str(alarm.pk),
        "code": alarm.code,
        "message": alarm.message,
        "severity": alarm.severity,
        "status": alarm.status,
        "guidance": _alarm_guidance(alarm.code),
        "job_id": str(alarm.job_id) if alarm.job_id else None,
        "actions": _alarm_actions(alarm),
        "created_at": alarm.created_at.isoformat(),
    }


def _serialize_outbox(event):
    """返回待投递事实的进度。"""
    return {
        "id": str(event.pk),
        "kind": event.kind,
        "status": event.status,
        "attempts": event.attempts,
        "occurred_at": event.occurred_at.isoformat(),
        "job_id": str(event.job_id),
        "line_id": event.payload.get("line_id"),
        "barcode": event.payload.get("barcode"),
        "receipt": _serialize_receipt(getattr(event, "deliveryreceipt", None)),
    }


def _serialize_receipt(receipt):
    """返回上游回执的模式与重放标记，模拟与正式回执可辨。"""
    if receipt is None or not receipt.pk:
        return None
    return {
        "mode": receipt.mode,
        "replayed": receipt.replayed,
        "received_at": receipt.received_at.isoformat(),
    }


def _serialize_schedule(schedule):
    """返回盘点计划、下一次执行时间及最近一次触发结果。"""
    return {
        "id": str(schedule.pk),
        "scope": schedule.scope,
        "interval_minutes": schedule.interval_minutes,
        "enabled": schedule.enabled,
        "next_run_at": schedule.next_run_at.isoformat(),
        "last_attempt_at": (
            schedule.last_attempt_at.isoformat() if schedule.last_attempt_at else None
        ),
        "last_result": schedule.last_result,
        "last_detail": schedule.last_detail,
        "last_job_id": str(schedule.last_job_id) if schedule.last_job_id else None,
    }


def station_summary(station):
    """返回站点列表和操作台共享的状态。"""
    return {
        "id": station.slug,
        "name": station.name,
        "online": station.online,
        "status": station.status if station.online else "offline",
        "light_on": station.light_on,
    }


def station_state(station):
    """读取指定站点的操作台投影。"""
    station.refresh_from_db()
    shipped = set(
        JobLine.objects.filter(
            job__station=station,
            job__kind=Job.Kind.OUTBOUND,
            status=Job.Status.COMPLETED,
        ).values_list("job__reference", "barcode")
    )
    intents = []
    for intent in station.intents.order_by("reference"):
        remaining = [
            barcode for barcode in intent.barcodes if (intent.reference, barcode) not in shipped
        ]
        if remaining:
            intents.append(
            {
                "reference": intent.reference,
                "barcodes": remaining,
                "source": intent.source,
                "external_id": intent.external_id,
                "status": intent.status,
            }
        )
    history = station.jobs.order_by("-created_at").prefetch_related(
        "lines__slot",
        "lines__buffer",
        "lines__source_line__job",
        "lines__source_line__slot",
    )
    jobs = list(history.filter(status__in=ACTIVE))
    jobs.extend(history.exclude(status__in=ACTIVE)[:100])
    schedules = list(station.schedules.order_by("scope", "pk"))
    # 保留计划指向的盘点作业，避免它滑出近期列表后无法定位。
    historical_schedule_jobs = {schedule.last_job_id for schedule in schedules} - {
        None, *(job.pk for job in jobs)
    }
    if historical_schedule_jobs:
        jobs.extend(history.filter(pk__in=historical_schedule_jobs))
    weight = {Todo.Priority.HIGH: 0, Todo.Priority.MEDIUM: 1, Todo.Priority.LOW: 2}
    todos = sorted(
        station.todos.select_related("line", "job").filter(status=Todo.Status.OPEN),
        key=lambda todo: (weight.get(todo.priority, 1), todo.created_at, todo.pk),
    )
    todos.extend(
        station.todos.select_related("line", "job")
        .filter(status=Todo.Status.DONE)
        .order_by("-resolved_at", "pk")[:50]
    )
    return {
        "station": station_summary(station),
        "simulator": {
            "online": station.online,
            "sink_online": station.sink_online,
            "authorize": station.authorize,
        },
        "slots": [_serialize_slot(slot) for slot in _slot_projection(station)],
        "jobs": [_serialize_job(job) for job in jobs],
        "alarms": [
            _serialize_alarm(alarm)
            for alarm in station.alarms.select_related("job").order_by("-created_at")[:100]
        ],
        "audit": [
            {
                "id": str(row.pk),
                "action": row.action,
                "detail": row.detail,
                "actor": row.actor,
                "created_at": row.created_at.isoformat(),
            }
            for row in station.audit.order_by("-created_at")[:100]
        ],
        "outbox": [
            _serialize_outbox(event)
            for event in station.outbox.select_related("deliveryreceipt").order_by("-occurred_at")[:100]
        ],
        "schedules": [_serialize_schedule(schedule) for schedule in schedules],
        "intents": intents,
        "todos": [_serialize_todo(todo) for todo in todos],
        "material_sink": material.current_sink().mode,
    }


def _scope_name(scope):
    """盘点范围的展示名称。"""
    return "全站" if scope == "all" else f"{scope} 区"


RECORD_KINDS = ("alarms", "audit", "jobs")


def _query_int(value, name, low, high):
    """解析分页参数，越界或非整数按无效查询处理。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = None
    if number is None or not low <= number <= high:
        raise DomainError("INVALID_RECORDS_QUERY", f"{name} 取值无效。", 400)
    return number


def _query_datetime(value, name):
    """解析 ISO 时间窗，空值表示不限制。"""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise DomainError("INVALID_RECORDS_QUERY", f"{name} 不是有效时间。", 400) from None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def _time_window(query, params, field):
    """按时间窗过滤查询集。"""
    since, until = _query_datetime(params.get("since"), "since"), _query_datetime(params.get("until"), "until")
    if since:
        query = query.filter(**{f"{field}__gte": since})
    if until:
        query = query.filter(**{f"{field}__lte": until})
    return query


def records(station, params):
    """按类别分页返回告警、审计和作业历史，供记录页筛选。"""
    kind = params.get("kind", "alarms")
    if kind not in RECORD_KINDS:
        raise DomainError("INVALID_RECORDS_QUERY", "未知的记录类别。", 400)
    page = _query_int(params.get("page", 1), "page", 1, 1_000_000)
    page_size = _query_int(params.get("page_size", 25), "page_size", 1, 100)
    offset = (page - 1) * page_size
    if kind == "alarms":
        query = station.alarms.select_related("job").order_by("-created_at", "-pk")
        if params.get("severity"):
            query = query.filter(severity=params["severity"])
        if params.get("status"):
            query = query.filter(status=params["status"])
        query = _time_window(query, params, "created_at")
        items = [_serialize_alarm(alarm) for alarm in query[offset : offset + page_size]]
    elif kind == "audit":
        query = station.audit.order_by("-created_at", "-pk")
        if params.get("action"):
            query = query.filter(action=params["action"])
        if params.get("actor"):
            query = query.filter(actor=params["actor"])
        query = _time_window(query, params, "created_at")
        items = [
            {
                "id": str(row.pk),
                "action": row.action,
                "detail": row.detail,
                "actor": row.actor,
                "created_at": row.created_at.isoformat(),
            }
            for row in query[offset : offset + page_size]
        ]
    else:
        query = station.jobs.order_by("-created_at", "-pk").prefetch_related(
            "lines__slot",
            "lines__buffer",
            "lines__source_line__job",
            "lines__source_line__slot",
        )
        if params.get("job_kind"):
            query = query.filter(kind=params["job_kind"])
        if params.get("reference"):
            query = query.filter(reference=params["reference"])
        if params.get("barcode"):
            query = query.filter(lines__barcode=params["barcode"]).distinct()
        if params.get("status"):
            query = query.filter(status=params["status"])
        query = _time_window(query, params, "created_at")
        items = [_serialize_job(job) for job in query[offset : offset + page_size]]
    return {"kind": kind, "items": items, "total": query.count(), "page": page, "page_size": page_size}


def trace(station, barcode):
    """按条码组装时间线：作业、移动、盘点变化、投递事件、告警、待办和审计。"""
    barcode = (barcode or "").strip()
    if not barcode or len(barcode) > 120:
        raise DomainError("INVALID_BARCODE", "请输入要追溯的物料条码。", 400)
    lines = list(
        JobLine.objects.filter(job__station=station, barcode=barcode)
        .select_related("job", "slot", "buffer")
        .order_by("job__created_at", "position")
    )
    observations = list(
        Observation.objects.filter(job__station=station)
        .filter(Q(expected=barcode) | Q(observed=barcode))
        .select_related("job", "slot")
        .order_by("job__created_at", "slot__code")
    )
    jobs = {line.job_id: line.job for line in lines}
    for row in observations:
        jobs.setdefault(row.job_id, row.job)
    if not lines and not observations:
        raise DomainError("TRACE_NOT_FOUND", "站内没有该条码的记录。", 404)
    timeline = []
    for line in lines:
        job = line.job
        timeline.append(
            {
                "at": job.created_at.isoformat(),
                "kind": job.kind,
                "job_id": str(job.pk),
                "line_id": str(line.pk),
                "reference": job.reference,
                "slot": line.slot.code,
                "buffer": line.buffer.code if line.buffer_id else None,
                "status": line.status,
                "detail": f"{JOB_KIND_NAMES[job.kind]}作业 · 来源 {line.slot.code}"
                + (f" → 交接 {line.buffer.code}" if line.buffer_id else ""),
            }
        )
        if line.arrived_at:
            # 出库到达交接位，入库和退回到达目标位。
            destination = line.buffer if job.kind == Job.Kind.OUTBOUND else line.slot
            timeline.append(
                {
                    "at": line.arrived_at.isoformat(),
                    "kind": "move",
                    "job_id": str(job.pk),
                    "line_id": str(line.pk),
                    "reference": job.reference,
                    "slot": line.slot.code,
                    "buffer": line.buffer.code if line.buffer_id else None,
                    "status": "arrived",
                    "detail": f"设备回报到达 {destination.code}",
                }
            )
    for row in observations:
        timeline.append(
            {
                "at": (row.observed_at or row.job.created_at).isoformat(),
                "kind": "stocktake",
                "job_id": str(row.job_id),
                "line_id": None,
                "reference": None,
                "slot": row.slot.code,
                "buffer": None,
                "status": row.job.status,
                "detail": "盘点 {}：账面 {} · 实盘 {}{}".format(
                    _scope_name(row.job.scope),
                    row.expected or "空位",
                    "读取失败" if row.read_failed else row.observed or "空位",
                    f" · {_decision_name(row.decision)}" if row.decision else "",
                ),
            }
        )
    for event in Outbox.objects.filter(station=station, job_id__in=jobs).order_by("occurred_at"):
        changes = [
            change
            for change in event.payload.get("changes", [])
            if barcode in (change.get("before"), change.get("after"))
        ]
        if event.payload.get("barcode") == barcode or changes:
            detail = " · ".join(
                f"{change.get('before') or '空位'}→{change.get('after') or '空位'}" for change in changes
            )
            timeline.append(
                {
                    "at": event.occurred_at.isoformat(),
                    "kind": "event",
                    "job_id": str(event.job_id),
                    "line_id": event.payload.get("line_id"),
                    "reference": None,
                    "slot": None,
                    "buffer": None,
                    "status": event.status,
                    "detail": f"{event.kind} 事实{f' · {detail}' if detail else ''}",
                }
            )
    counted = {row.job_id for row in observations}
    for alarm in Alarm.objects.filter(station=station).filter(
        Q(job_id__in=jobs) | Q(message__icontains=barcode)
    ).order_by("created_at"):
        timeline.append(
            {
                "at": alarm.created_at.isoformat(),
                "kind": "alarm",
                "job_id": str(alarm.job_id) if alarm.job_id else None,
                "line_id": None,
                "reference": None,
                "slot": None,
                "buffer": None,
                "status": alarm.status,
                "detail": f"{alarm.code} · {alarm.message}",
            }
        )
    for todo in Todo.objects.filter(station=station).filter(
        Q(line__in=lines) | Q(job_id__in=counted, kind=Todo.Kind.STOCKTAKE)
    ).order_by("created_at"):
        timeline.append(
            {
                "at": (todo.resolved_at or todo.created_at).isoformat(),
                "kind": "todo",
                "job_id": str(todo.job_id),
                "line_id": str(todo.line_id) if todo.line_id else None,
                "reference": None,
                "slot": None,
                "buffer": None,
                "status": todo.status,
                "detail": f"{TODO_KIND_NAMES.get(todo.kind, todo.kind)} · {todo.message}"
                + (f" · {todo.decision}" if todo.decision else ""),
            }
        )
    for row in Audit.objects.filter(station=station, detail__icontains=barcode).order_by("created_at"):
        timeline.append(
            {
                "at": row.created_at.isoformat(),
                "kind": "audit",
                "job_id": None,
                "line_id": None,
                "reference": None,
                "slot": None,
                "buffer": None,
                "status": "recorded",
                "detail": f"{row.action} · {row.actor} · {row.detail}",
            }
        )
    timeline.sort(key=lambda item: item["at"])
    current = _slot_projection(station).filter(barcode=barcode).first()
    return {
        "barcode": barcode,
        "current": _serialize_slot(current) if current else None,
        "records": timeline,
    }


def _decision_name(decision):
    """复核决策的展示名称。"""
    return {"apply": "按实盘调整", "keep": "保留账面"}.get(decision, decision)


TODO_KIND_NAMES = {Todo.Kind.PICKUP: "取板", Todo.Kind.REVIEW: "位置核对", Todo.Kind.STOCKTAKE: "盘点复核"}
JOB_KIND_NAMES = {Job.Kind.INBOUND: "入库", Job.Kind.OUTBOUND: "出库", Job.Kind.RETURN: "退回", Job.Kind.STOCKTAKE: "盘点"}


def _emit(station, job, kind, payload, occurred_at=None):
    """与当前物理事实一起保存待投递记录。"""
    now = timezone.now()
    return Outbox.objects.create(
        station=station,
        job=job,
        kind=kind,
        payload=payload,
        occurred_at=occurred_at or now,
        next_attempt_at=now,
    )


def _returnable_line(station, barcode):
    last_transfer = (
        JobLine.objects.filter(
            job__station=station,
            job__kind__in=(Job.Kind.OUTBOUND, Job.Kind.RETURN),
            barcode=barcode,
            status=Job.Status.COMPLETED,
        )
        .select_related("job", "slot")
        .order_by("-job__created_at", "-job_id")
        .first()
    )
    if (
        last_transfer
        and last_transfer.job.kind == Job.Kind.OUTBOUND
        and not last_transfer.return_lines.filter(status=Job.Status.COMPLETED).exists()
    ):
        return last_transfer
    return None


def _serialize_return_source(line):
    return {
        "job_id": str(line.job_id),
        "line_id": str(line.pk),
        "reference": line.job.reference,
        "slot_code": line.slot.code,
    }


def return_source(station, barcode):
    line = _returnable_line(station, barcode)
    if line is None:
        raise DomainError("RETURN_NOT_FOUND", "此条码没有待退回的原出库记录。", 404)
    return _serialize_return_source(line)


def _receive_start(station, actor, payload, kind):
    """根据缓存观测和目标位状态预留入站作业。"""
    _require_ready(station)
    storage = _lookup(station.slots.filter(kind=Slot.Kind.STORAGE), payload["slot_id"], "目标库位")
    buffer = _lookup(station.slots.filter(kind=Slot.Kind.BUFFER), payload["buffer_id"], "交接位")
    barcode = payload["barcode"]
    reference = payload.get("reference", "")
    for slot, location in ((buffer, "交接位"), (storage, "目标库位")):
        if slot.reserved_by_id:
            raise DomainError("SLOT_RESERVED", f"{location} {slot.code} 已被预留。")
        if not slot.enabled or slot.unknown:
            raise DomainError("SLOT_UNAVAILABLE", f"{location} {slot.code} 当前无法使用。")
    if station.slots.filter(barcode=barcode).exclude(pk=buffer.pk).exists():
        raise DomainError("BARCODE_EXISTS", "此条码物料已在站内，请核对交接位和现有位置。")
    if buffer.barcode is None:
        raise DomainError("BUFFER_EMPTY", "交接位无料，请核对缓存后重试。")
    if buffer.barcode != barcode:
        raise DomainError("BUFFER_BARCODE_MISMATCH", "交接位条码与扫码条码不一致。")
    if storage.barcode is not None:
        raise DomainError("SLOT_OCCUPIED", f"目标库位 {storage.code} 已被占用。")
    source_line = _returnable_line(station, barcode)
    if kind == Job.Kind.RETURN and (
        source_line is None
        or source_line.job.reference != reference
        or str(payload.get("source_line_id", source_line.pk)) != str(source_line.pk)
    ):
        raise DomainError("RETURN_NOT_FOUND", "此条码没有与来源匹配的待退回出库记录。")
    if kind == Job.Kind.INBOUND and source_line:
        raise DomainError("RETURN_REQUIRED", "已出站物料须使用退回作业。")
    job = Job.objects.create(
        station=station,
        kind=kind,
        reference=reference,
        deadline_at=timezone.now() + timedelta(minutes=10),
    )
    JobLine.objects.create(
        job=job, barcode=barcode, slot=storage, buffer=buffer, source_line=source_line,
    )
    _reserve(job, storage, buffer)
    _audit(station, f"{kind}.start", job.pk, actor)
    return {"job": _serialize_job(job)}


def _receive_confirm(station, actor, payload, kind):
    """确认已收到搬运回报的入站作业。"""
    job = _job(station, payload, kind)
    if job.status == Job.Status.COMPLETED:
        return {"job": _serialize_job(job)}
    _require_status(job, Job.Status.AWAITING_CONFIRMATION)
    line = job.lines.select_related("slot", "buffer").get()
    if (
        line.slot.barcode != line.barcode
        or line.slot.unknown
        or line.slot.reserved_by_id != job.pk
    ):
        raise DomainError("PHYSICAL_MISMATCH", "目标库位与模拟搬运回报不一致，请核对位置。")
    _finish(job, Job.Status.COMPLETED)
    if kind == Job.Kind.RETURN:
        _emit(
            station, job, Outbox.Kind.RETURN,
            {
                "barcode": line.barcode,
                "reference": job.reference,
                "source_job_id": str(line.source_line.job_id),
                "source_line_id": str(line.source_line_id),
            },
        )
    _audit(station, f"{kind}.confirm", job.pk, actor)
    return {"job": _serialize_job(job)}


def _outbound_start(station, actor, payload):
    """验证出库意图和裁决后预留所有出库物料。"""
    _require_ready(station)
    if not Simulator.allows_outbound(station):
        raise DomainError("AUTHORIZATION_DENIED", "模拟执行平台拒绝本次出库。", 403)
    reference, barcodes = payload["reference"], payload["barcodes"]
    intent = station.intents.filter(reference=reference).first()
    if (
        not barcodes
        or len(set(barcodes)) != len(barcodes)
        or intent is None
        or not set(barcodes).issubset(intent.barcodes)
    ):
        raise DomainError("INVALID_INTENT", "物料条码与有效的出库意图不匹配。")
    if JobLine.objects.filter(
        job__station=station,
        job__kind=Job.Kind.OUTBOUND,
        job__reference=reference,
        barcode__in=barcodes,
        status=Job.Status.COMPLETED,
    ).exists():
        raise DomainError("ALREADY_OUTBOUND", "该领用意图含已出站物料。")
    if intent.status != Intent.Status.ISSUED:
        raise DomainError("INTENT_REVOKED", "该领用单已撤销或完成，不能再出库。")
    slots = [
        station.slots.filter(kind=Slot.Kind.STORAGE, barcode=barcode).first()
        for barcode in barcodes
    ]
    if None in slots:
        raise DomainError("BARCODE_NOT_AVAILABLE", "所选物料不在可出库的存储位。")
    for slot in slots:
        _available(slot)
    if not _empty_buffers(station).exists():
        raise DomainError("BUFFER_UNAVAILABLE", "没有空闲缓存位。")
    job = Job.objects.create(
        station=station,
        kind=Job.Kind.OUTBOUND,
        reference=reference,
        deadline_at=timezone.now() + timedelta(minutes=15),
    )
    JobLine.objects.bulk_create(
        [
            JobLine(job=job, barcode=barcode, slot=slot, position=position)
            for position, (barcode, slot) in enumerate(zip(barcodes, slots, strict=True))
        ]
    )
    _reserve(job, *slots)
    _audit(station, "outbound.start", job.pk, actor)
    return {"job": _serialize_job(job)}


def _outbound_confirm(station, actor, payload):
    """确认单件物料离站并保存出库事实。"""
    _require_ready(station, allow_paused=True)
    job = _job(station, payload, Job.Kind.OUTBOUND)
    _require_status(job, Job.Status.AWAITING_CONFIRMATION)
    line = _lookup(job.lines.select_related("buffer"), payload["line_id"], "作业行")
    if line.status != Job.Status.AWAITING_CONFIRMATION:
        raise DomainError("INVALID_STATE", "此物料尚未进入人工交接阶段。")
    buffer = line.buffer
    if buffer.barcode != line.barcode:
        raise DomainError("PHYSICAL_MISMATCH", "缓存位的实际条码与交接条码不一致。")
    buffer.barcode = None
    buffer.reserved_by = None
    buffer.save(update_fields=["barcode", "reserved_by"])
    line.status = Job.Status.COMPLETED
    line.save(update_fields=["status"])
    _close_todo(line, Todo.Kind.PICKUP, "picked", actor)
    _emit(
        station,
        job,
        Outbox.Kind.OUT,
        {
            "barcode": line.barcode,
            "reference": job.reference,
            "job_id": str(job.pk),
            "line_id": str(line.pk),
        },
    )
    next_status = (
        Job.Status.PENDING
        if job.lines.filter(status=Job.Status.PENDING).exists()
        else Job.Status.COMPLETED
    )
    if next_status == Job.Status.COMPLETED:
        _finish(job, next_status)
    else:
        _set_job(job, next_status)
    _audit(station, "outbound.confirm", line.pk, actor)
    return {"job": _serialize_job(job)}


def _cancel(station, actor, payload):
    """取消尚未派发的作业，保留已观察到的板料位置。"""
    job = _job(station, payload)
    _require_status(job, *ACTIVE)
    if job.kind in (Job.Kind.INBOUND, Job.Kind.RETURN, Job.Kind.OUTBOUND):
        _require_status(job, Job.Status.PENDING)
    if job.kind == Job.Kind.OUTBOUND and job.lines.exclude(status=Job.Status.PENDING).exists():
        raise DomainError(
            "INVALID_STATE", "已有物料在途或待取板，请使用终止交接并核对位置。"
        )
    _finish(job, Job.Status.CANCELLED)
    if job.kind == Job.Kind.STOCKTAKE:
        _close_job_todo(job, Todo.Kind.STOCKTAKE, "cancelled", actor)
    _audit(station, "job.cancel", job.pk, actor)
    return {"job": _serialize_job(job)}


def _terminate_outbound(job, actor, reason):
    """终止未完成行：待搬运保留原位，在途标为待核对，待取板滞留交接位。

    已取走的行与 OUT 事实保留。只有设备尚未回报到达的在途物料才把来源位和
    交接位都标为未知，并生成位置核对待办。
    """
    terminated = []
    for line in job.lines.select_related("slot", "buffer").exclude(status=Job.Status.COMPLETED):
        if line.status == Job.Status.RUNNING:
            _mark_in_transit_unknown(job, line, "在途中断")
        elif line.status == Job.Status.AWAITING_CONFIRMATION:
            _close_todo(line, Todo.Kind.PICKUP, "terminated", actor)
        terminated.append({"line_id": str(line.pk), "barcode": line.barcode})
    picked = job.lines.filter(status=Job.Status.COMPLETED).count()
    _finish(job, Job.Status.CANCELLED)
    _audit(
        job.station,
        "outbound.terminate",
        f"{job.pk} 终止 {len(terminated)} 件，已取走 {picked} 件 · {reason}",
        actor,
    )
    job.refresh_from_db()
    return {"job": _serialize_job(job), "terminated": terminated, "picked": picked}


def _outbound_terminate(station, actor, payload):
    """操作员终止交接，服务端逐件保留最后已知位置。"""
    job = _job(station, payload, Job.Kind.OUTBOUND)
    _require_status(job, *ACTIVE)
    return _terminate_outbound(job, actor, payload.get("reason", ""))


def _interrupt_transfer(job, actor, cause):
    """设备断线、超时或到达校验失败中断搬运：位置不明转人工核对。"""
    for line in job.lines.select_related("slot", "buffer").exclude(status=Job.Status.COMPLETED):
        if line.status == Job.Status.RUNNING:
            _mark_in_transit_unknown(job, line, cause)
        elif line.status == Job.Status.AWAITING_CONFIRMATION:
            Slot.objects.filter(pk=line.buffer_id).update(unknown=True)
            line.buffer.refresh_from_db()
            _close_todo(line, Todo.Kind.PICKUP, "interrupted", actor)
            _open_todo(
                job.station,
                job,
                line,
                Todo.Kind.REVIEW,
                f"位置核对 {line.barcode} · 最后已知 {line.buffer.code}，{cause}",
            )
    _finish(job, Job.Status.FAILED)
    _audit(job.station, "job.interrupted", f"{job.pk} · {cause}", actor)


def _mark_in_transit_unknown(job, line, cause):
    """在途物料位置不明：来源位与交接位标为待核对，并生成位置核对待办。"""
    Slot.objects.filter(pk__in=[line.slot_id, line.buffer_id]).update(unknown=True)
    line.slot.refresh_from_db()
    line.buffer.refresh_from_db()
    _open_todo(
        job.station,
        job,
        line,
        Todo.Kind.REVIEW,
        f"位置核对 {line.barcode} · 最后已知 {line.slot.code}，{cause}",
    )


def _interrupt_job(job, actor, cause):
    """按作业类型中断已到期的作业。"""
    if job.kind == Job.Kind.OUTBOUND:
        _interrupt_transfer(job, actor, cause)
    else:
        _finish(job, Job.Status.FAILED)
    _alarm(job.station, "JOB_TIMEOUT", "物料作业超时，请检查实际库位。", job)


def _scope_slots(station, scope):
    """解析整站或单一分区的盘点范围。"""
    query = station.slots.all() if scope == "all" else station.slots.filter(zone=scope)
    slots = list(query)
    if not slots:
        raise DomainError("INVALID_SCOPE", "受理的盘点范围内没有库位。", 400)
    return slots


def _stocktake_start(station, actor, payload):
    """冻结范围内的作业写入，并记录盘点起始状态。"""
    _require_ready(station)
    scope = payload["scope"]
    slots = _scope_slots(station, scope)
    if any(slot.reserved_by_id for slot in slots):
        raise DomainError("SCOPE_BUSY", "盘点范围内还有活动作业。")
    job = Job.objects.create(
        station=station, kind=Job.Kind.STOCKTAKE, status=Job.Status.RUNNING, scope=scope
    )
    Observation.objects.bulk_create(
        [Observation(job=job, slot=slot, expected=slot.barcode) for slot in slots]
    )
    _reserve(job, *slots)
    _audit(station, "stocktake.start", job.pk, actor)
    return {"job": _serialize_job(job)}


def _stocktake_observe(station, actor, payload):
    """记录一个库位的条码、显式空位或读取失败，读失败可在复核阶段重读。"""
    _require_ready(station)
    job = _job(station, payload, Job.Kind.STOCKTAKE)
    observation = job.observations.filter(slot_id=payload["slot_id"]).first()
    if observation is None:
        raise DomainError("SLOT_OUTSIDE_SCOPE", "此库位不属于当前盘点范围。", 404)
    if job.status == Job.Status.AWAITING_REVIEW:
        if not (observation.read_failed and not observation.decision):
            raise DomainError("INVALID_STATE", "仅读取失败的库位可以在复核阶段重读。")
    else:
        _require_status(job, Job.Status.RUNNING)
    read_failed = payload.get("read_failed", False)
    observation.observed = None if read_failed else payload.get("barcode")
    observation.recorded = True
    observation.read_failed = read_failed
    observation.observed_at = timezone.now()
    observation.save(update_fields=["observed", "recorded", "read_failed", "observed_at"])
    if read_failed or observation.observed != observation.expected:
        station.slots.filter(pk=observation.slot_id).update(unknown=True)
    _audit(station, "stocktake.observe", observation.slot_id, actor)
    return {"job": _serialize_job(job)}


def _stocktake_submit(station, actor, payload):
    """提交全部观察，审核通过前保持占用不变。"""
    job = _job(station, payload, Job.Kind.STOCKTAKE)
    _require_status(job, Job.Status.RUNNING)
    if job.observations.filter(recorded=False).exists():
        raise DomainError("OBSERVATIONS_INCOMPLETE", "请完成当前范围内每个库位的观察。")
    counts = Counter(job.observations.exclude(observed=None).values_list("observed", flat=True))
    outside = station.slots.exclude(reserved_by=job).filter(barcode__in=counts)
    if any(count > 1 for count in counts.values()) or outside.exists():
        raise DomainError("DUPLICATE_BARCODE", "同一条码出现在多个站内库位。请核对并重录。")
    _set_job(job, Job.Status.AWAITING_REVIEW)
    _open_todo(
        station,
        job,
        None,
        Todo.Kind.STOCKTAKE,
        f"盘点复核 · {_scope_name(job.scope)} · {len(_serialize_job(job)['differences'])} 项差异",
    )
    _audit(station, "stocktake.submit", job.pk, actor)
    return {"job": _serialize_job(job)}


def _stocktake_review(station, actor, payload):
    """逐行复核差异：按实盘调整或保留账面，未选和失败项保留待后续处理。

    同一批调整先整体检查站内条码唯一，再一起写入并形成一条 ADJUST 事实。
    重复提交相同决策返回同一结果，不重复审计或投递；全部差异决定后才释放
    范围预留并形成快照。
    """
    job = _job(station, payload, Job.Kind.STOCKTAKE)
    if job.status != Job.Status.COMPLETED:
        _require_status(job, Job.Status.AWAITING_REVIEW)
    observations = {
        str(row.slot_id): row for row in job.observations.select_related("slot")
    }
    reviewed, failed, pending = [], [], {}
    for item in payload["decisions"]:
        row = observations.get(str(item["slot_id"]))
        reason = item.get("reason", "")
        if row is None:
            failed.append(
                {"slot_id": item["slot_id"], "code": "NOT_FOUND", "message": "该库位不在盘点范围内。"}
            )
        elif not _is_difference(row):
            failed.append(
                {"slot_id": item["slot_id"], "code": "NOT_DIFFERENCE", "message": "该库位不是待复核差异。"}
            )
        elif row.decision:
            if row.decision == item["decision"] and row.reason == reason:
                reviewed.append(str(row.slot_id))
            else:
                failed.append(
                    {
                        "slot_id": str(row.slot_id),
                        "code": "ALREADY_REVIEWED",
                        "message": f"{row.slot.code} 已复核，不能更改决策。",
                    }
                )
        elif row.read_failed and item["decision"] == "apply":
            failed.append(
                {
                    "slot_id": str(row.slot_id),
                    "code": "READ_FAILED",
                    "message": f"{row.slot.code} 读取失败，请重读或按账面保留。",
                }
            )
        else:
            pending[str(row.slot_id)] = (row, item["decision"], reason)
    if pending:
        barcodes = dict(station.slots.values_list("pk", "barcode"))
        for slot_id, (row, decision, _) in pending.items():
            if decision == "apply":
                barcodes[row.slot_id] = row.observed
        seen = {}
        for slot_id, barcode in barcodes.items():
            if barcode is None:
                continue
            if barcode in seen:
                raise DomainError(
                    "DUPLICATE_BARCODE",
                    f"条码 {barcode} 会同时出现在多个库位，请把相关库位一并复核。",
                )
            seen[barcode] = slot_id
        changes = []
        now = timezone.now()
        applied = []
        for row, decision, reason in pending.values():
            before = row.slot.barcode
            row.decision, row.reason, row.reviewed_at, row.reviewed_by = (
                decision,
                reason,
                now,
                _actor_name(actor),
            )
            row.save(update_fields=["decision", "reason", "reviewed_at", "reviewed_by"])
            row.slot.unknown = False
            if decision == "apply" and before != row.observed:
                applied.append((row, before))
            else:
                row.slot.save(update_fields=["unknown"])
            _audit(
                station,
                "stocktake.review",
                f"{row.slot.code} {_display(before)}→"
                f"{_display(row.observed if decision == 'apply' else before)}"
                f" {'按实盘调整' if decision == 'apply' else '保留账面'} · {reason}",
                actor,
            )
            reviewed.append(str(row.slot_id))
        # 先清空再写入，互换条码时不会触发站内条码唯一约束。
        for row, _ in applied:
            row.slot.barcode = None
            row.slot.save(update_fields=["barcode", "unknown"])
        for row, before in applied:
            row.slot.barcode = row.observed
            row.slot.save(update_fields=["barcode", "unknown"])
            changes.append({"slot_id": str(row.slot_id), "before": before, "after": row.observed})
        if changes:
            _emit(
                station,
                job,
                Outbox.Kind.ADJUST,
                {"scope": job.scope, "changes": changes, "reason": "stocktake"},
            )
        _resolve_position_todos(station, actor)
    remaining = sum(
        1 for row in job.observations.all() if _is_difference(row) and not row.decision
    )
    if remaining == 0 and job.status != Job.Status.COMPLETED:
        _finalize_stocktake(job, actor)
    return {
        "job": _serialize_job(job),
        "reviewed": len(reviewed),
        "failed": failed,
        "remaining": remaining,
    }


def _finalize_stocktake(job, actor):
    """释放范围预留；完整且可解释的整站盘点才形成快照。"""
    slot_ids = [str(pk) for pk in job.observations.values_list("slot_id", flat=True)]
    explained = job.observations.filter(recorded=True, read_failed=False)
    for row in explained:
        if not _is_difference(row):
            job.station.slots.filter(pk=row.slot_id).update(unknown=False)
    observations = list(job.observations.all())
    if job.scope == "all":
        unknown = job.station.slots.filter(pk__in=slot_ids, unknown=True).exists()
        if unknown:
            _audit(job.station, "stocktake.snapshot_skipped", job.pk, actor)
        else:
            barcodes = sorted(
                code
                for code in job.station.slots.filter(pk__in=slot_ids).values_list(
                    "barcode", flat=True
                )
                if code
            )
            _emit(
                job.station,
                job,
                Outbox.Kind.SNAPSHOT,
                {"barcodes": barcodes},
                occurred_at=max(row.observed_at for row in observations if row.observed_at),
            )
    _finish(job, Job.Status.COMPLETED)
    _close_job_todo(job, Todo.Kind.STOCKTAKE, "reviewed", actor)
    _resolve_position_todos(job.station, actor)
    _audit(job.station, "stocktake.complete", job.pk, actor)


def _display(barcode):
    """审计详情中的空位写法。"""
    return barcode or "空位"


def _stocktake_approve(station, actor, payload):
    """兼容整场审核：把全部未决差异按实盘调整。"""
    job = _job(station, payload, Job.Kind.STOCKTAKE)
    _require_status(job, Job.Status.AWAITING_REVIEW)
    decisions = [
        {"slot_id": str(row.slot_id), "decision": "apply"}
        for row in job.observations.all()
        if _is_difference(row) and not row.decision
    ]
    return _stocktake_review(
        station, actor, {"job_id": payload["job_id"], "decisions": decisions}
    )


def _schedule_create(station, actor, payload):
    """为一个范围创建定时盘点。"""
    scope = payload["scope"]
    _scope_slots(station, scope)
    if station.schedules.filter(scope=scope, enabled=True).exists():
        raise DomainError("SCHEDULE_EXISTS", "此范围已存在启用的盘点计划。")
    interval = payload["interval_minutes"]
    schedule = station.schedules.create(
        scope=scope,
        interval_minutes=interval,
        next_run_at=timezone.now() + timedelta(minutes=interval),
    )
    _audit(station, "schedule.create", schedule.pk, actor)
    return {"schedule": _serialize_schedule(schedule)}


def _schedule_disable(station, actor, payload):
    """停用后续定时盘点。"""
    schedule = _lookup(station.schedules.all(), payload["schedule_id"], "盘点计划")
    schedule.enabled = False
    schedule.save(update_fields=["enabled"])
    _audit(station, "schedule.disable", schedule.pk, actor)
    return {"schedule": _serialize_schedule(schedule)}


def _alarm_resolve(station, actor, payload):
    """保存人工处置，终止时保留关联作业的物理位置。"""
    alarm = _lookup(station.alarms.select_related("job"), payload["alarm_id"], "报警")
    if alarm.status != "open":
        raise DomainError("INVALID_STATE", "此报警已处置。")
    decision = payload["decision"]
    if decision == "terminate" and alarm.job and alarm.job.status in ACTIVE:
        if alarm.job.kind == Job.Kind.OUTBOUND:
            _terminate_outbound(alarm.job, actor, f"alarm {alarm.code}")
        else:
            _finish(alarm.job, Job.Status.CANCELLED)
    alarm.status = "terminated" if decision == "terminate" else "acknowledged"
    alarm.save(update_fields=["status"])
    _audit(station, f"alarm.{decision}", alarm.pk, actor)
    return {"alarm": _serialize_alarm(alarm)}


def _control(station, actor, payload):
    """处理站点暂停、恢复、停止和灯控。"""
    if not station.online:
        raise DomainError("STATION_OFFLINE", "站点离线。")
    command = payload["command"]
    statuses = {"initialize": "ready", "pause": "paused", "resume": "ready", "stop": "stopped"}
    if command in ("light_on", "light_off"):
        station.light_on = command == "light_on"
        station.save(update_fields=["light_on"])
    else:
        if station.status == "stopped" and command in ("pause", "resume"):
            raise DomainError("INVALID_STATE", "站点已停止，请先初始化。")
        station.status = statuses[command]
        station.save(update_fields=["status"])
        if command == "stop":
            jobs = station.jobs.filter(status__in=ACTIVE).exclude(kind=Job.Kind.STOCKTAKE)
            for job in jobs.exclude(
                kind__in=(Job.Kind.INBOUND, Job.Kind.RETURN),
                status=Job.Status.AWAITING_CONFIRMATION,
            ):
                if job.kind == Job.Kind.OUTBOUND:
                    _terminate_outbound(job, actor, "control.stop")
                else:
                    _finish(job, Job.Status.CANCELLED)
                    _audit(station, "job.cancel", job.pk, actor)
    _audit(station, f"control.{command}", station.slug, actor)
    return {"station": station_summary(station)}


def _slot_toggle(station, actor, payload):
    """按站点锁内读取的占用状态变更分配限制。"""
    slot = _lookup(_slot_projection(station), payload["slot_id"], "库位")
    _set_slot_enabled(slot, actor, payload.get("enabled", not slot.enabled), payload.get("reason"))
    return {"slot": _serialize_slot(slot)}


def _set_slot_enabled(slot, actor, enabled, reason):
    if slot.enabled == enabled:
        return
    if not enabled:
        if slot.unknown:
            raise DomainError("SLOT_UNKNOWN", f"{slot.code} 的占用待核对，无法停用。")
        if slot.reserved_by_id:
            raise DomainError("SLOT_RESERVED", f"{slot.code} 已被作业预留，无法停用。")
        if slot.barcode is not None:
            raise DomainError("SLOT_OCCUPIED", f"{slot.code} 有料，无法停用。")
    slot.enabled = enabled
    slot.save(update_fields=["enabled"])
    if reason:
        operation = "解除停用" if enabled else "停用"
        detail = f"{slot.code} ({slot.pk}) {operation} · {reason}"
    else:
        detail = slot.code
    _audit(slot.station, "slot.toggle", detail, actor)


def _buffer_toggle(station, actor, payload):
    """按交接位返回变更结果，允许单独重试失败项。"""
    slot_ids = payload["slot_ids"]
    buffers = station.slots.filter(kind=Slot.Kind.BUFFER).in_bulk(slot_ids)
    succeeded = []
    failed = []
    for slot_id in slot_ids:
        slot = buffers.get(slot_id)
        try:
            if slot is None:
                raise DomainError("NOT_FOUND", "当前站点没有该交接位。")
            _set_slot_enabled(slot, actor, payload["enabled"], payload["reason"])
        except DomainError as error:
            failed.append({"id": str(slot_id), "code": error.code, "message": error.message})
        else:
            succeeded.append(str(slot_id))
    return {"succeeded": succeeded, "failed": failed}


def _outbox_retry(station, actor, payload):
    """重排投递失败的事实并保持原始标识与时间。"""
    event = _lookup(station.outbox.all(), payload["event_id"], "投递记录")
    if event.status not in (Outbox.Status.RETRY, Outbox.Status.DEAD_LETTER):
        raise DomainError("INVALID_STATE", "仅失败的投递可以补传。")
    if event.status == Outbox.Status.DEAD_LETTER:
        event.attempts = 0
    event.next_attempt_at = timezone.now()
    event.status = Outbox.Status.PENDING
    event.save(update_fields=["attempts", "next_attempt_at", "status"])
    _audit(station, "outbox.retry", event.pk, actor)
    return {"event": _serialize_outbox(event)}


def _intents_sync(station, actor, payload):
    """操作员手动同步 Plane 领用单。"""
    return sync_intents(station, actor)


def _simulator_configure(station, actor, payload):
    """修改模拟器连接和授权开关。"""
    fields = {
        name: payload[name] for name in ("online", "sink_online", "authorize") if name in payload
    }
    if "online" in fields and station.online and not fields["online"]:
        _alarm(station, "STATION_OFFLINE", "模拟设备连接已断开。", severity="high")
        interrupted = station.jobs.filter(
            kind=Job.Kind.OUTBOUND,
            status__in=(Job.Status.RUNNING, Job.Status.AWAITING_CONFIRMATION),
        )
        for job in interrupted:
            _interrupt_transfer(job, actor, "设备断线")
            _alarm(
                station,
                "HANDOFF_UNCERTAIN",
                "设备断线时在途或待取板物料位置不明，请盘点相关库位。",
                job,
                "high",
            )
    for name, value in fields.items():
        setattr(station, name, value)
    station.save(update_fields=fields)
    _audit(station, "simulator.configure", ", ".join(sorted(fields)), actor)
    return {
        "simulator": {
            "online": station.online,
            "sink_online": station.sink_online,
            "authorize": station.authorize,
        }
    }


def _simulator_buffer(station, actor, payload):
    """模拟独立的交接位放板或取板观测。"""
    _require_ready(station)
    buffer = _lookup(_slot_projection(station).filter(kind=Slot.Kind.BUFFER), payload["buffer_id"], "交接位")
    _available(buffer)
    barcode = payload["barcode"]
    if barcode and buffer.barcode not in (None, barcode):
        raise DomainError("SLOT_OCCUPIED", "交接位已有其他物料，请先模拟取走。")
    if barcode and station.slots.filter(barcode=barcode).exclude(pk=buffer.pk).exists():
        raise DomainError("BARCODE_EXISTS", "此条码物料已在站内。")
    buffer.barcode = barcode
    buffer.save(update_fields=["barcode"])
    _audit(station, "simulator.buffer", {"code": buffer.code, "barcode": barcode}, actor)
    return {"slot": _serialize_slot(buffer)}


ACTIONS = {
    "outbound.start": _outbound_start,
    "outbound.confirm": _outbound_confirm,
    "outbound.terminate": _outbound_terminate,
    "job.cancel": _cancel,
    "stocktake.start": _stocktake_start,
    "stocktake.observe": _stocktake_observe,
    "stocktake.submit": _stocktake_submit,
    "stocktake.approve": _stocktake_approve,
    "stocktake.review": _stocktake_review,
    "schedule.create": _schedule_create,
    "schedule.disable": _schedule_disable,
    "alarm.resolve": _alarm_resolve,
    "control": _control,
    "slot.toggle": _slot_toggle,
    "buffer.toggle": _buffer_toggle,
    "outbox.retry": _outbox_retry,
    "intents.sync": _intents_sync,
    "simulator.configure": _simulator_configure,
    "simulator.buffer": _simulator_buffer,
}


@transaction.atomic
def perform(station, actor, action, payload):
    """执行并保存一个已通过 API 验证的站点动作。"""
    station = Station.objects.select_for_update().get(pk=station.pk)
    if action in ("inbound.start", "return.start", "inbound.confirm", "return.confirm"):
        kind, operation = action.split(".")
        handler = _receive_start if operation == "start" else _receive_confirm
        return handler(station, actor, payload, kind)
    handler = ACTIONS.get(action)
    if handler is None:
        raise DomainError("ACTION_NOT_FOUND", "该站点动作不存在。", 404)
    return handler(station, actor, payload)


def _empty_buffers(station):
    """返回能够接收物料的空闲缓存位。"""
    return station.slots.filter(
        kind=Slot.Kind.BUFFER,
        barcode=None,
        enabled=True,
        unknown=False,
        reserved_by=None,
    )


def _dispatch(job):
    """模拟设备接受命令：预留交接位并把下一件标为在途，等待到达回报。"""
    line = job.lines.filter(status=Job.Status.PENDING).select_related("slot", "buffer").first()
    if line is None:
        return
    if job.kind == Job.Kind.OUTBOUND:
        intent = job.station.intents.filter(reference=job.reference).first()
        if intent is not None and intent.status != Intent.Status.ISSUED:
            _finish(job, Job.Status.FAILED)
            _alarm(job.station, "INTENT_REVOKED", "Plane 已撤销或完成该领用单，停止派发。", job)
            _audit(job.station, "job.failed", job.pk)
            return
        if not Simulator.allows_outbound(job.station):
            _finish(job, Job.Status.FAILED)
            _alarm(job.station, "AUTHORIZATION_DENIED", "模拟执行平台撤回了作业授权。", job)
            _audit(job.station, "job.failed", job.pk)
            return
        buffer = _empty_buffers(job.station).first()
        if buffer is None:
            return
        _reserve(job, buffer)
        line.buffer = buffer
    elif job.kind == Job.Kind.RETURN and not line.source_line_id:
        raise DomainError("RETURN_NOT_FOUND", "退回作业缺少可核实的原出库记录，请重新创建。")
    line.status = Job.Status.RUNNING
    line.save(update_fields=["status", "buffer"])
    _set_job(job, Job.Status.RUNNING)
    _audit(job.station, "job.dispatched", line.pk)


def _complete(job):
    """应用模拟设备的到达回报：登记位置并进入待取板或待确认。"""
    line = job.lines.filter(status=Job.Status.RUNNING).select_related("slot", "buffer").first()
    if line is None:
        return
    if job.kind == Job.Kind.OUTBOUND:
        buffer = line.buffer
        if (
            buffer.barcode is not None
            or buffer.unknown
            or not buffer.enabled
            or buffer.reserved_by_id != job.pk
            or line.slot.barcode != line.barcode
        ):
            raise DomainError("SLOT_UNAVAILABLE", "交接位或来源库位已变化，请核对后重试。")
        _move(line.slot, buffer, line.barcode)
        line.slot.reserved_by = None
        line.slot.save(update_fields=["reserved_by"])
    elif job.kind in (Job.Kind.INBOUND, Job.Kind.RETURN):
        if any(
            slot.reserved_by_id != job.pk or slot.unknown or not slot.enabled
            for slot in (line.buffer, line.slot)
        ):
            raise DomainError("SLOT_UNAVAILABLE", "交接位或目标库位已变化，请核对后重试。")
        _move(line.buffer, line.slot, line.barcode)
        # 搬运回报已登记，人工确认不再受设备等待时限影响。
        job.deadline_at = None
        job.save(update_fields=["deadline_at"])
    line.arrived_at = timezone.now()
    line.status = Job.Status.AWAITING_CONFIRMATION
    line.save(update_fields=["status", "arrived_at"])
    _set_job(job, Job.Status.AWAITING_CONFIRMATION)
    if job.kind == Job.Kind.OUTBOUND:
        _open_todo(
            job.station, job, line, Todo.Kind.PICKUP, f"取板 {line.barcode} · 缓存 {line.buffer.code}"
        )
    _audit(job.station, "job.awaiting_confirmation", job.pk)


def _advance_delivery(event, now):
    """按 plane-material.v1 投递事实；盘点调整按试点规则只保留本地记录。

    可重试的失败按退避计划补传并最终进入待补传；契约拒绝、未绑定批次和载荷冲突
    直接进入待补传并告警，人工核对后补传。
    """
    event.attempts += 1
    if event.kind == Outbox.Kind.ADJUST:
        event.status = Outbox.Status.LOCAL
        event.save(update_fields=["attempts", "status"])
        _audit(
            event.station,
            "outbox.local",
            f"{event.pk} ADJUST 保留本地，盘点差异经快照与 Plane 盘点单处理",
        )
        return
    sink = material.current_sink()
    try:
        simulated = sink.mode == "simulated"
        payload = material.material_payload(
            event, material.bindings_for(event.station, event, simulated=simulated), simulated
        )
        receipt = sink.deliver(event, payload)
    except material.ContractError as error:
        if error.retryable and event.attempts < OUTBOX_LIMIT:
            event.status = Outbox.Status.RETRY
            event.next_attempt_at = now + timedelta(seconds=2**event.attempts)
        else:
            event.status = Outbox.Status.DEAD_LETTER
            code = error.code if not error.retryable else "DELIVERY_FAILED"
            message = error.message if not error.retryable else "上游投递连续失败，等待人工补传。"
            severity = "medium" if error.retryable else "high"
            _alarm(event.station, code, message, event.job, severity)
            _audit(event.station, "outbox.dead_letter", f"{event.pk} {event.kind} · {error.code}")
        event.save(update_fields=["attempts", "status", "next_attempt_at"])
        return
    DeliveryReceipt.objects.update_or_create(
        event=event,
        defaults={
            "received_at": receipt.received_at,
            "mode": sink.mode,
            "digest": material.digest(payload),
            "replayed": receipt.replayed,
            "response": receipt.response,
        },
    )
    event.status = Outbox.Status.DELIVERED
    event.delivered_at = receipt.received_at
    event.save(update_fields=["attempts", "status", "delivered_at"])


def sync_intents(station, actor=None):
    """从 Plane 同步已发放领用单；撤销的意图阻断后续派发。"""
    sink = material.current_sink()
    if sink.mode != "plane":
        return {"source": sink.mode, "synced": 0, "revoked": 0, "unmapped": []}
    try:
        results = sink.fetch_intents(station)
    except material.ContractError as error:
        raise DomainError(error.code, error.message, 502 if error.retryable else 409) from None
    seen, synced, revoked, unmapped = set(), 0, 0, []
    now = timezone.now()
    bindings = list(station.bindings.all())
    for item in results:
        withdrawal = item.get("withdrawal_id")
        if not withdrawal:
            raise DomainError("reagent_invalid", "出库意图缺少 withdrawal_id。", 502)
        seen.add(withdrawal)
        existing = station.intents.filter(source=Intent.Source.PLANE, external_id=withdrawal).first()
        if item.get("status") != "ISSUED":
            if existing is not None and existing.status == Intent.Status.ISSUED:
                existing.status = Intent.Status.REVOKED
                existing.synced_at = now
                existing.save(update_fields=["status", "synced_at"])
                revoked += 1
            continue
        barcodes, pending_unmapped = [], []
        for line in item.get("lines", []):
            try:
                needed = int(Decimal(str(line.get("quantity", 0))))
            except (InvalidOperation, ValueError):
                raise DomainError("reagent_invalid", "出库意图的数量不是合法数值。", 502) from None
            bound = [binding.barcode for binding in bindings if binding.lot_id == line.get("lot_id")]
            if len(bound) < needed:
                pending_unmapped.append(line.get("lot_id"))
                continue
            barcodes.extend(bound[:needed])
        unmapped.extend(pending_unmapped)
        if pending_unmapped:
            continue
        if existing is None:
            station.intents.create(
                reference=withdrawal,
                external_id=withdrawal,
                source=Intent.Source.PLANE,
                barcodes=barcodes,
                synced_at=now,
            )
        else:
            existing.barcodes = barcodes
            existing.status = Intent.Status.ISSUED
            existing.synced_at = now
            existing.save(update_fields=["barcodes", "status", "synced_at"])
        synced += 1
    revoked += station.intents.filter(
        source=Intent.Source.PLANE, status=Intent.Status.ISSUED
    ).exclude(external_id__in=seen).update(status=Intent.Status.REVOKED, synced_at=now)
    if unmapped:
        _alarm(
            station,
            "INTENT_LOT_UNMAPPED",
            f"领用单含未绑定或绑定不足的批次：{', '.join(sorted(set(unmapped)))}，保留待核对。",
        )
    _audit(station, "intents.sync", f"同步 {synced} 张，撤销 {revoked} 张", actor)
    return {"source": "plane", "synced": synced, "revoked": revoked, "unmapped": sorted(set(unmapped))}


def sync_all_intents():
    """Beat 定时同步已绑定站点的领用单；模拟接收端无需同步。"""
    if settings.RELYA_MATERIAL_SINK != "plane":
        return
    for station in Station.objects.exclude(plane_station_id=""):
        try:
            with transaction.atomic():
                Station.objects.select_for_update().get(pk=station.pk)
                sync_intents(station)
        except DomainError as error:
            _alarm(station, error.code, error.message)


@transaction.atomic
def _tick_station(station_id, now):
    """按站点加锁，推进已到期的事务。"""
    station = Station.objects.select_for_update().get(pk=station_id)
    for job in station.jobs.filter(status__in=ACTIVE, deadline_at__lte=now).order_by("deadline_at"):
        _interrupt_job(job, None, "作业超时")
        _audit(station, "job.timeout", job.pk)
    if station.online:
        # 软暂停和停止派发期间仍登记在途结果，不再派发新命令。
        running = station.jobs.filter(
            kind__in=(Job.Kind.OUTBOUND, Job.Kind.INBOUND, Job.Kind.RETURN),
            status=Job.Status.RUNNING,
        ).order_by("created_at")
        for job in running[:25]:
            try:
                with transaction.atomic():
                    _complete(job)
            except DomainError as error:
                _interrupt_transfer(job, None, error.message)
                _alarm(station, error.code, error.message, job, severity="high")
    if station.online and station.status == "ready":
        pending = station.jobs.filter(status=Job.Status.PENDING).order_by("created_at")
        for job in pending[:25]:
            try:
                with transaction.atomic():
                    _dispatch(job)
            except DomainError as error:
                _finish(job, Job.Status.FAILED)
                _alarm(station, error.code, error.message, job, severity="high")
                _audit(station, "job.failed", job.pk)
        for schedule in station.schedules.filter(enabled=True, next_run_at__lte=now).order_by(
            "next_run_at"
        ):
            schedule.last_attempt_at = now
            try:
                job = _stocktake_start(station, None, {"scope": schedule.scope})["job"]
            except DomainError as error:
                if error.code == "SCOPE_BUSY":
                    # 范围内仍有活动作业：保留到期的 next_run_at，下一个周期继续尝试并留痕一次。
                    if schedule.last_result != CountSchedule.Result.DEFERRED_BUSY:
                        _audit(station, "schedule.deferred", f"{schedule.pk} {schedule.scope}")
                    schedule.last_result = CountSchedule.Result.DEFERRED_BUSY
                    schedule.last_detail = ""
                    schedule.last_job = None
                    schedule.save(update_fields=_SCHEDULE_RESULT_FIELDS)
                    continue
                _alarm(station, error.code, error.message)
                schedule.last_result = CountSchedule.Result.FAILED
                schedule.last_detail = error.message[:200]
                schedule.last_job = None
            else:
                schedule.last_result = CountSchedule.Result.STARTED
                schedule.last_detail = ""
                schedule.last_job_id = job["id"]
            schedule.next_run_at = now + timedelta(minutes=schedule.interval_minutes)
            schedule.save(update_fields=["next_run_at", *_SCHEDULE_RESULT_FIELDS])
    for event in station.outbox.filter(
        status__in=(Outbox.Status.PENDING, Outbox.Status.RETRY),
        next_attempt_at__lte=now,
    ).order_by("occurred_at", "pk")[:50]:
        _advance_delivery(event, now)


def tick():
    """推进所有站点的模拟、定时盘点与投递。"""
    now = timezone.now()
    for station_id in Station.objects.order_by("pk").values_list("pk", flat=True):
        _tick_station(station_id, now)


@transaction.atomic
def seed_demo(group_sizes=DEMO_GROUPS):
    """创建独立演示站点、模拟库位和通用物料意图。"""
    station, created = Station.objects.get_or_create(slug="demo", defaults={"name": "演示工站"})
    if not created:
        return station
    for group, size in enumerate(group_sizes):
        zone = chr(ord("A") + group)
        for index in range(1, size + 1):
            occupied = {1: "MAT-0001", 2: "MAT-0002"}.get(index) if zone == "A" else None
            station.slots.create(
                code=f"{zone}-{index:02}",
                zone=zone,
                cabinet=zone,
                kind=Slot.Kind.STORAGE,
                barcode=occupied,
                **(
                    demo_position(group + 1, index)
                    if group_sizes == DEMO_GROUPS else {}
                ),
            )
    for index in range(1, 3):
        station.slots.create(
            code=f"BUFFER-{index:02}", zone="缓存区", cabinet="缓存区", kind=Slot.Kind.BUFFER
        )
    station.intents.create(reference="OUT-1001", barcodes=["MAT-0001", "MAT-0002"])
    return station
