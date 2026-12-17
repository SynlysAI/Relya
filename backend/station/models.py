import uuid
from typing import ClassVar

from django.conf import settings
from django.db import models
from django.db.models import Q

from .topology import DEMO_DEVICE_ID


class Station(models.Model):
    """站点及本地模拟器状态。

    ``plane_station_id`` 与 ``plane_location_id`` 对应 Plane 的站端绑定和站端库位，
    为空表示尚未绑定，``plane-material.v1`` 事件与快照不会投递。
    """

    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=120)
    online = models.BooleanField(default=True)
    sink_online = models.BooleanField(default=True)
    authorize = models.BooleanField(default=True)
    status = models.CharField(max_length=16, default="ready")
    light_on = models.BooleanField(default=False)
    plane_station_id = models.CharField(max_length=128, blank=True)
    plane_location_id = models.CharField(max_length=128, blank=True)


class Membership(models.Model):
    """用户在单个站点的角色。"""

    class Role(models.TextChoices):
        VIEWER = "viewer"
        OPERATOR = "operator"
        REVIEWER = "reviewer"
        ADMIN = "admin"

    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(max_length=12, choices=Role.choices, default=Role.VIEWER)
    department = models.CharField(max_length=120, blank=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["station", "user"], name="station_unique_member")
        ]


class PlaneIdentity(models.Model):
    """把一个 Plane 部署中的用户关联到站点授权和作业使用的本地用户。"""

    deployment_id = models.CharField("Plane 部署标识", max_length=100)
    plane_user_id = models.UUIDField("Plane 用户 ID")
    display_name = models.CharField("显示名", max_length=150)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="plane_identity"
    )

    class Meta:
        verbose_name = "Plane 身份"
        verbose_name_plural = "Plane 身份"
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=["deployment_id", "plane_user_id"], name="station_unique_plane_identity"
            )
        ]


class ActionReceipt(models.Model):
    """保存请求指纹和首次成功响应。"""

    station = models.ForeignKey(Station, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    key = models.UUIDField()
    digest = models.CharField(max_length=64)
    response = models.JSONField()

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=["station", "user", "key"], name="station_unique_receipt"
            )
        ]


class Job(models.Model):
    """站点物料作业及其当前阶段。"""

    class Kind(models.TextChoices):
        INBOUND = "inbound"
        OUTBOUND = "outbound"
        STOCKTAKE = "stocktake"
        RETURN = "return"

    class Status(models.TextChoices):
        PENDING = "pending"
        AWAITING_CONFIRMATION = "awaiting_confirmation"
        RUNNING = "running"
        AWAITING_REVIEW = "awaiting_review"
        COMPLETED = "completed"
        CANCELLED = "cancelled"
        FAILED = "failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="jobs")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PENDING)
    reference = models.CharField(max_length=120, blank=True)
    scope = models.CharField(max_length=80, blank=True)
    deadline_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes: ClassVar = [models.Index(fields=["station", "status"])]


class Slot(models.Model):
    """库位或缓存位的占用和作业预留。"""

    class Kind(models.TextChoices):
        STORAGE = "storage"
        BUFFER = "buffer"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="slots")
    code = models.CharField(max_length=40)
    zone = models.CharField(max_length=80)
    cabinet = models.CharField(max_length=80)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    barcode = models.CharField(max_length=120, null=True, blank=True)
    enabled = models.BooleanField(default=True)
    unknown = models.BooleanField(default=False)
    reserved_by = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL)
    device_id = models.CharField(max_length=80, null=True, blank=True)
    column = models.PositiveSmallIntegerField(null=True, blank=True)
    row = models.PositiveSmallIntegerField(null=True, blank=True)
    max_height_mm = models.PositiveSmallIntegerField(null=True, blank=True)
    display_column = models.PositiveSmallIntegerField(null=True, blank=True)
    display_row = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ("code",)
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["station", "code"], name="station_unique_slot_code"),
            models.UniqueConstraint(
                fields=["station", "barcode"],
                condition=Q(barcode__isnull=False),
                name="station_unique_barcode",
            ),
            models.CheckConstraint(
                condition=Q(column__isnull=True, row__isnull=True)
                | (
                    Q(kind="storage", device_id__isnull=False, column__isnull=False, row__isnull=False)
                    & ~Q(device_id="")
                    & Q(column__gt=0, row__gt=0)
                ),
                name="station_slot_device_position",
            ),
            models.CheckConstraint(
                condition=~Q(device_id=DEMO_DEVICE_ID) | Q(column__isnull=True)
                | Q(column__range=(1, 4), row__lte=14)
                | Q(column__range=(5, 8), row__lte=7)
                | Q(column__range=(9, 10), row__lte=4),
                name="station_slot_demo_bounds",
            ),
            models.CheckConstraint(
                condition=Q(display_column__isnull=True, display_row__isnull=True)
                | Q(
                    column__isnull=False,
                    display_column__isnull=False,
                    display_row__isnull=False,
                    display_column__gt=0,
                    display_row__gt=0,
                ),
                name="station_slot_display_position",
            ),
            models.CheckConstraint(
                condition=Q(max_height_mm__isnull=True) | Q(kind="storage", max_height_mm__gt=0),
                name="station_slot_positive_height",
            ),
            models.UniqueConstraint(
                fields=["station", "device_id", "column", "row"],
                condition=Q(kind="storage", column__isnull=False),
                name="station_unique_device_position",
            ),
            models.UniqueConstraint(
                fields=["station", "device_id", "display_column", "display_row"],
                condition=Q(kind="storage", display_column__isnull=False),
                name="station_unique_display_position",
            ),
        ]


class JobLine(models.Model):
    """单件条码的作业目标、缓存和处理状态。

    出库行依次经历待搬运、搬运中（在途）、待取板和已取走。终止或中断的行保留
    ``slot``（来源位）与 ``buffer``（交接位），``arrived_at`` 为空表示设备尚未
    回报到达，最后已知位置仍是来源位。
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="lines")
    barcode = models.CharField(max_length=120)
    status = models.CharField(max_length=24, choices=Job.Status.choices, default=Job.Status.PENDING)
    slot = models.ForeignKey(Slot, on_delete=models.PROTECT, related_name="job_lines")
    buffer = models.ForeignKey(
        Slot, null=True, blank=True, on_delete=models.PROTECT, related_name="buffer_lines"
    )
    source_line = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.RESTRICT, related_name="return_lines"
    )
    position = models.PositiveIntegerField(default=0)
    arrived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("position",)
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["job", "barcode"], name="station_unique_job_barcode"),
            models.UniqueConstraint(
                fields=["source_line"],
                condition=Q(status="completed"),
                name="station_one_return_per_outbound_line",
            ),
        ]


class Observation(models.Model):
    """盘点采集时的预期占用和独立的观察结果。

    ``recorded`` 为真表示该库位已有明确结果：``observed`` 为空是空位观测，
    ``read_failed`` 为真是设备读取失败。差异行由复核员逐行决定 ``apply``（按实盘
    调整）或 ``keep``（保留账面），并记录原因与复核人。
    """

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="observations")
    slot = models.ForeignKey(Slot, on_delete=models.PROTECT)
    expected = models.CharField(max_length=120, null=True, blank=True)
    observed = models.CharField(max_length=120, null=True, blank=True)
    recorded = models.BooleanField(default=False)
    read_failed = models.BooleanField(default=False)
    observed_at = models.DateTimeField(null=True, blank=True)
    decision = models.CharField(max_length=12, blank=True)
    reason = models.CharField(max_length=120, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.CharField(max_length=150, blank=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["job", "slot"], name="station_unique_count_slot")
        ]


class Intent(models.Model):
    """只读的出库意图：演示数据来自合成台账，正式环境来自 Plane 已发放领用单。

    ``status`` 为 ``issued`` 时允许派发；Plane 侧撤销或完成后标为 ``revoked``，
    阻断尚未派发的出库。
    """

    class Source(models.TextChoices):
        SIMULATED = "simulated"
        PLANE = "plane"

    class Status(models.TextChoices):
        ISSUED = "issued"
        REVOKED = "revoked"

    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="intents")
    reference = models.CharField(max_length=120)
    barcodes = models.JSONField(default=list)
    source = models.CharField(max_length=12, choices=Source.choices, default=Source.SIMULATED)
    external_id = models.CharField(max_length=128, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ISSUED)
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=["station", "reference"], name="station_unique_intent_ref"
            ),
            models.UniqueConstraint(
                fields=["station", "external_id"],
                condition=~Q(external_id=""),
                name="station_unique_intent_external",
            ),
        ]


class MaterialBinding(models.Model):
    """条码到 Plane 批次的绑定；未绑定的条码不猜测批次，事件保留待核对。"""

    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="bindings")
    barcode = models.CharField(max_length=120)
    lot_id = models.CharField(max_length=128)
    unit = models.CharField(max_length=32, default="EA")
    quantity = models.DecimalField(max_digits=12, decimal_places=6, default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["station", "barcode"], name="station_unique_binding")
        ]


class Todo(models.Model):
    """按作业行或作业去重的人工待办，关闭时记录决策与操作者。"""

    class Kind(models.TextChoices):
        PICKUP = "pickup"
        REVIEW = "review"
        STOCKTAKE = "stocktake"

    class Status(models.TextChoices):
        OPEN = "open"
        DONE = "done"

    class Priority(models.TextChoices):
        LOW = "low"
        MEDIUM = "medium"
        HIGH = "high"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="todos")
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="todos")
    line = models.ForeignKey(JobLine, null=True, blank=True, on_delete=models.PROTECT, related_name="todos")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    priority = models.CharField(max_length=12, choices=Priority.choices, default=Priority.MEDIUM)
    message = models.CharField(max_length=240)
    decision = models.CharField(max_length=24, blank=True)
    resolved_by = models.CharField(max_length=150, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["line", "kind"], name="station_unique_line_todo"),
            models.UniqueConstraint(
                fields=["job", "kind"],
                condition=Q(line__isnull=True),
                name="station_unique_job_todo",
            ),
        ]


class Alarm(models.Model):
    """待处置或已完成处置的站点报警。"""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="alarms")
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL)
    code = models.CharField(max_length=48)
    message = models.CharField(max_length=240)
    severity = models.CharField(max_length=12)
    status = models.CharField(max_length=16, default="open")
    created_at = models.DateTimeField(auto_now_add=True)


class Audit(models.Model):
    """追加写入的人工和系统操作记录。"""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="audit")
    action = models.CharField(max_length=80)
    detail = models.CharField(max_length=240)
    actor = models.CharField(max_length=150, default="system")
    created_at = models.DateTimeField(auto_now_add=True)


class Outbox(models.Model):
    """与物理事实同事务保存的待投递记录。"""

    class Kind(models.TextChoices):
        OUT = "OUT"
        RETURN = "RETURN"
        ADJUST = "ADJUST"
        SNAPSHOT = "SNAPSHOT"

    class Status(models.TextChoices):
        PENDING = "pending"
        RETRY = "retry"
        DELIVERED = "delivered"
        DEAD_LETTER = "dead_letter"
        LOCAL = "local"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="outbox")
    job = models.ForeignKey(Job, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    occurred_at = models.DateTimeField()
    next_attempt_at = models.DateTimeField()
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes: ClassVar = [models.Index(fields=["station", "status", "next_attempt_at"])]


class DeliveryReceipt(models.Model):
    """上游接收端按源事件标识保存的持久确认，区分模拟与正式回执。"""

    class Mode(models.TextChoices):
        SIMULATED = "simulated"
        PLANE = "plane"

    event = models.OneToOneField(Outbox, primary_key=True, on_delete=models.CASCADE)
    received_at = models.DateTimeField()
    mode = models.CharField(max_length=12, choices=Mode.choices, default=Mode.SIMULATED)
    digest = models.CharField(max_length=64, blank=True)
    replayed = models.BooleanField(default=False)
    response = models.JSONField(default=dict, blank=True)


class CountSchedule(models.Model):
    """站点整站或选区盘点的定时计划。

    ``last_*`` 字段记录最近一次到期的触发结果：``started`` 表示已生成盘点作业，
    ``deferred_busy`` 表示范围内有活动作业而延期（下次仍会重试），``failed`` 表示
    站点未就绪等原因未能启动，详情保存在 ``last_detail``。
    """

    class Result(models.TextChoices):
        STARTED = "started"
        DEFERRED_BUSY = "deferred_busy"
        FAILED = "failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="schedules")
    scope = models.CharField(max_length=80)
    interval_minutes = models.PositiveIntegerField()
    enabled = models.BooleanField(default=True)
    next_run_at = models.DateTimeField()
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_result = models.CharField(max_length=16, blank=True, choices=Result.choices)
    last_detail = models.CharField(max_length=200, blank=True)
    last_job = models.ForeignKey(
        Job, null=True, blank=True, on_delete=models.SET_NULL, related_name="schedules"
    )

    class Meta:
        constraints: ClassVar = [
            models.CheckConstraint(
                condition=Q(interval_minutes__gt=0), name="station_schedule_positive_interval"
            ),
            models.UniqueConstraint(
                fields=["station", "scope"], condition=Q(enabled=True), name="station_active_scope"
            ),
        ]
