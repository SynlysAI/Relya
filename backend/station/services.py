from collections import Counter
from datetime import timedelta

from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from .models import (
    Alarm,
    Audit,
    Job,
    JobLine,
    Observation,
    Outbox,
    Slot,
    Station,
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
        actor=actor.get_username() if actor else "system",
    )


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
                "return_source": (
                    _serialize_return_source(line.source_line) if line.source_line_id else None
                ),
            }
            for line in job.lines.all()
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
            }
            for row in observations
        ]
        data["differences"] = [
            {
                "slot_id": str(row.slot_id),
                "code": row.slot.code,
                "expected": row.expected,
                "observed": row.observed,
                "kind": "extra"
                if row.expected is None
                else "missing"
                if row.observed is None
                else "mismatch",
            }
            for row in observations
            if row.recorded and row.expected != row.observed
        ]
    return data


def _serialize_alarm(alarm):
    """返回报警状态及处置结果。"""
    return {
        "id": str(alarm.pk),
        "code": alarm.code,
        "message": alarm.message,
        "severity": alarm.severity,
        "status": alarm.status,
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
    }


def _serialize_schedule(schedule):
    """返回盘点计划及下一次执行时间。"""
    return {
        "id": str(schedule.pk),
        "scope": schedule.scope,
        "interval_minutes": schedule.interval_minutes,
        "enabled": schedule.enabled,
        "next_run_at": schedule.next_run_at.isoformat(),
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
            intents.append({"reference": intent.reference, "barcodes": remaining})
    history = station.jobs.order_by("-created_at").prefetch_related(
        "lines__source_line__job", "lines__source_line__slot",
    )
    jobs = list(history.filter(status__in=ACTIVE))
    jobs.extend(history.exclude(status__in=ACTIVE)[:100])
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
            _serialize_alarm(alarm) for alarm in station.alarms.order_by("-created_at")[:100]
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
            _serialize_outbox(event) for event in station.outbox.order_by("-occurred_at")[:100]
        ],
        "schedules": [
            _serialize_schedule(schedule) for schedule in station.schedules.order_by("scope", "pk")
        ],
        "intents": intents,
    }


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
    _emit(station, job, Outbox.Kind.OUT, {"barcode": line.barcode, "reference": job.reference})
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
    """取消作业，保留已观察到的板料位置。"""
    job = _job(station, payload)
    _require_status(job, *ACTIVE)
    if job.kind in (Job.Kind.INBOUND, Job.Kind.RETURN):
        _require_status(job, Job.Status.PENDING)
    _finish(job, Job.Status.CANCELLED)
    _audit(station, "job.cancel", job.pk, actor)
    return {"job": _serialize_job(job)}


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
    """记录一个库位的条码或显式空位观察。"""
    _require_ready(station)
    job = _job(station, payload, Job.Kind.STOCKTAKE)
    _require_status(job, Job.Status.RUNNING)
    observation = job.observations.filter(slot_id=payload["slot_id"]).first()
    if observation is None:
        raise DomainError("SLOT_OUTSIDE_SCOPE", "此库位不属于当前盘点范围。", 404)
    observation.observed = payload["barcode"]
    observation.recorded = True
    observation.observed_at = timezone.now()
    observation.save(update_fields=["observed", "recorded", "observed_at"])
    if observation.observed != observation.expected:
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
    _audit(station, "stocktake.submit", job.pk, actor)
    return {"job": _serialize_job(job)}


def _stocktake_approve(station, actor, payload):
    """审核盘点并保存变更后的站点物理视图与事实。"""
    job = _job(station, payload, Job.Kind.STOCKTAKE)
    _require_status(job, Job.Status.AWAITING_REVIEW)
    observations = list(job.observations.select_related("slot"))
    barcodes = [row.observed for row in observations if row.observed is not None]
    if station.slots.exclude(reserved_by=job).filter(barcode__in=barcodes).exists():
        raise DomainError("DUPLICATE_BARCODE", "审核时发现有其他库位占用了相同条码。")
    station.slots.filter(reserved_by=job).update(barcode=None, unknown=False)
    for row in observations:
        if row.observed is not None:
            station.slots.filter(pk=row.slot_id).update(barcode=row.observed)
    differences = [
        {"slot_id": str(row.slot_id), "before": row.expected, "after": row.observed}
        for row in observations
        if row.expected != row.observed
    ]
    if differences:
        _emit(
            station,
            job,
            Outbox.Kind.ADJUST,
            {"scope": job.scope, "changes": differences, "reason": "stocktake"},
        )
    if job.scope == "all":
        _emit(
            station,
            job,
            Outbox.Kind.SNAPSHOT,
            {"barcodes": sorted(barcodes)},
            occurred_at=max(row.observed_at for row in observations),
        )
    _finish(job, Job.Status.COMPLETED)
    _audit(station, "stocktake.approve", job.pk, actor)
    return {"job": _serialize_job(job)}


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
            for job in station.jobs.filter(status__in=ACTIVE).exclude(kind=Job.Kind.STOCKTAKE).exclude(
                kind__in=(Job.Kind.INBOUND, Job.Kind.RETURN), status=Job.Status.AWAITING_CONFIRMATION,
            ):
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


def _simulator_configure(station, actor, payload):
    """修改模拟器连接和授权开关。"""
    fields = {
        name: payload[name] for name in ("online", "sink_online", "authorize") if name in payload
    }
    if "online" in fields and station.online and not fields["online"]:
        _alarm(station, "STATION_OFFLINE", "模拟设备连接已断开。", severity="high")
        for job in station.jobs.filter(kind=Job.Kind.OUTBOUND, status=Job.Status.AWAITING_CONFIRMATION):
            _mark_handoff_unknown(job)
            _finish(job, Job.Status.FAILED)
            _alarm(station, "HANDOFF_UNCERTAIN", "交接中设备断线，请盘点相关库位。", job, "high")
            _audit(station, "job.interrupted", job.pk, actor)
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
    "job.cancel": _cancel,
    "stocktake.start": _stocktake_start,
    "stocktake.observe": _stocktake_observe,
    "stocktake.submit": _stocktake_submit,
    "stocktake.approve": _stocktake_approve,
    "schedule.create": _schedule_create,
    "schedule.disable": _schedule_disable,
    "alarm.resolve": _alarm_resolve,
    "control": _control,
    "slot.toggle": _slot_toggle,
    "buffer.toggle": _buffer_toggle,
    "outbox.retry": _outbox_retry,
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


def _advance_job(job):
    """应用模拟搬运回报并进入人工确认。"""
    line = job.lines.filter(status=Job.Status.PENDING).select_related("slot", "buffer").first()
    if line is None:
        return
    if job.kind == Job.Kind.OUTBOUND:
        if not Simulator.allows_outbound(job.station):
            _finish(job, Job.Status.FAILED)
            _alarm(job.station, "AUTHORIZATION_DENIED", "模拟执行平台撤回了作业授权。", job)
            _audit(job.station, "job.failed", job.pk)
            return
        buffer = _empty_buffers(job.station).first()
        if buffer is None:
            return
        _move(line.slot, buffer, line.barcode)
        _reserve(job, buffer)
        line.slot.reserved_by = None
        line.slot.save(update_fields=["reserved_by"])
        line.buffer = buffer
    elif job.kind in (Job.Kind.INBOUND, Job.Kind.RETURN):
        if job.kind == Job.Kind.RETURN and not line.source_line_id:
            raise DomainError("RETURN_NOT_FOUND", "退回作业缺少可核实的原出库记录，请重新创建。")
        if any(
            slot.reserved_by_id != job.pk or slot.unknown or not slot.enabled
            for slot in (line.buffer, line.slot)
        ):
            raise DomainError("SLOT_UNAVAILABLE", "交接位或目标库位已变化，请核对后重试。")
        _move(line.buffer, line.slot, line.barcode)
        # 搬运回报已登记，人工确认不再受设备等待时限影响。
        job.deadline_at = None
        job.save(update_fields=["deadline_at"])
    line.status = Job.Status.AWAITING_CONFIRMATION
    line.save(update_fields=["status", "buffer"])
    _set_job(job, Job.Status.AWAITING_CONFIRMATION)
    _audit(job.station, "job.awaiting_confirmation", job.pk)


def _advance_delivery(event, now):
    """模拟上游确认，失败时按退避计划补传。"""
    event.attempts += 1
    received_at = Simulator.deliver(event, now)
    if received_at is not None:
        event.status = Outbox.Status.DELIVERED
        event.delivered_at = received_at
    elif event.attempts >= OUTBOX_LIMIT:
        event.status = Outbox.Status.DEAD_LETTER
        _alarm(event.station, "DELIVERY_FAILED", "模拟上游投递连续失败，等待人工重试。", event.job)
    else:
        event.status = Outbox.Status.RETRY
        event.next_attempt_at = now + timedelta(seconds=2**event.attempts)
    event.save(update_fields=["attempts", "status", "delivered_at", "next_attempt_at"])


def _mark_handoff_unknown(job):
    """保留已知条码，并将受中断影响的交接位置标记为未知。"""
    if job.kind != Job.Kind.OUTBOUND:
        return
    lines = job.lines.filter(status=Job.Status.AWAITING_CONFIRMATION)
    job.station.slots.filter(pk__in=lines.values("buffer_id")).update(unknown=True)


@transaction.atomic
def _tick_station(station_id, now):
    """按站点加锁，推进已到期的事务。"""
    station = Station.objects.select_for_update().get(pk=station_id)
    for job in station.jobs.filter(status__in=ACTIVE, deadline_at__lte=now).order_by("deadline_at"):
        _mark_handoff_unknown(job)
        _finish(job, Job.Status.FAILED)
        _alarm(station, "JOB_TIMEOUT", "物料作业超时，请检查实际库位。", job)
        _audit(station, "job.timeout", job.pk)
    if station.online and station.status == "ready":
        for job in station.jobs.filter(status=Job.Status.PENDING).order_by("created_at")[:25]:
            try:
                with transaction.atomic():
                    _advance_job(job)
            except DomainError as error:
                _finish(job, Job.Status.FAILED)
                _alarm(station, error.code, error.message, job, severity="high")
                _audit(station, "job.failed", job.pk)
        for schedule in station.schedules.filter(enabled=True, next_run_at__lte=now).order_by(
            "next_run_at"
        ):
            try:
                _stocktake_start(station, None, {"scope": schedule.scope})
            except DomainError as error:
                if error.code == "SCOPE_BUSY":
                    continue
                _alarm(station, error.code, error.message)
            schedule.next_run_at = now + timedelta(minutes=schedule.interval_minutes)
            schedule.save(update_fields=["next_run_at"])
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
