"""Validation and station roles for the public action interface."""

from rest_framework import serializers


class ActionInput(serializers.Serializer):
    """Reject unrecognized fields and normalize identifiers for hashing."""

    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown = set(data) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({name: ["未知字段"] for name in sorted(unknown)})
        return super().to_internal_value(data)


class ScannedBarcode(ActionInput):
    barcode = serializers.CharField(max_length=120)


class Inbound(ScannedBarcode):
    slot_id = serializers.UUIDField()
    buffer_id = serializers.UUIDField()


class Return(Inbound):
    reference = serializers.CharField(max_length=120)
    source_line_id = serializers.UUIDField(required=False)


class SimulatedBuffer(ActionInput):
    buffer_id = serializers.UUIDField()
    barcode = serializers.CharField(max_length=120, allow_null=True)


class JobAction(ActionInput):
    job_id = serializers.UUIDField()


class Outbound(ActionInput):
    reference = serializers.CharField(max_length=120)
    barcodes = serializers.ListField(
        child=serializers.CharField(max_length=120), min_length=1, max_length=100
    )

    def validate_barcodes(self, value):
        if len(set(value)) != len(value):
            raise serializers.ValidationError("同一条码只能选择一次")
        return value


class ConfirmOutbound(JobAction):
    line_id = serializers.UUIDField()


class TerminateOutbound(JobAction):
    reason = serializers.CharField(required=False, max_length=120, allow_blank=True)


class ReviewDecision(serializers.Serializer):
    slot_id = serializers.UUIDField()
    decision = serializers.ChoiceField(choices=("apply", "keep"))
    reason = serializers.CharField(required=False, max_length=120, allow_blank=True)

    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown = set(data) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({name: ["未知字段"] for name in sorted(unknown)})
        return super().to_internal_value(data)


class ReviewStocktake(JobAction):
    decisions = serializers.ListField(
        child=ReviewDecision(), min_length=1, max_length=500
    )


class Stocktake(ActionInput):
    scope = serializers.CharField(max_length=80)


class Observe(JobAction):
    slot_id = serializers.UUIDField()
    barcode = serializers.CharField(required=False, max_length=120, allow_null=True)
    read_failed = serializers.BooleanField(default=False)

    def validate(self, attrs):
        if not attrs.get("read_failed") and "barcode" not in attrs:
            raise serializers.ValidationError({"barcode": "请填写观测条码或选择读取失败"})
        return attrs


class Schedule(Stocktake):
    interval_minutes = serializers.IntegerField(min_value=1, max_value=43200)


class DisableSchedule(ActionInput):
    schedule_id = serializers.UUIDField()


class AlarmDecision(ActionInput):
    alarm_id = serializers.UUIDField()
    decision = serializers.ChoiceField(choices=("acknowledge", "terminate"))


class Control(ActionInput):
    command = serializers.ChoiceField(
        choices=("initialize", "pause", "resume", "stop", "light_on", "light_off")
    )


class SlotToggle(ActionInput):
    slot_id = serializers.UUIDField()
    enabled = serializers.BooleanField(required=False)
    reason = serializers.CharField(required=False, max_length=120)

    def validate(self, attrs):
        if "enabled" in attrs and "reason" not in attrs:
            raise serializers.ValidationError({"reason": "请填写操作原因"})
        return attrs


class BufferToggle(ActionInput):
    slot_ids = serializers.ListField(child=serializers.UUIDField(), min_length=1, max_length=100)
    enabled = serializers.BooleanField()
    reason = serializers.CharField(max_length=120)

    def validate_slot_ids(self, value):
        return list(dict.fromkeys(value))


class Retry(ActionInput):
    event_id = serializers.UUIDField()


class Simulator(ActionInput):
    online = serializers.BooleanField(required=False)
    sink_online = serializers.BooleanField(required=False)
    authorize = serializers.BooleanField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("请选择需要更新的模拟器设置")
        return attrs


OPERATION = ("operator", "reviewer", "admin")
REVIEW = ("reviewer", "admin")
MANAGE = ("admin",)
ACTION_SPECS = {
    "inbound.start": (Inbound, OPERATION),
    "inbound.confirm": (JobAction, OPERATION),
    "return.start": (Return, OPERATION),
    "return.confirm": (JobAction, OPERATION),
    "outbound.start": (Outbound, OPERATION),
    "outbound.confirm": (ConfirmOutbound, OPERATION),
    "outbound.terminate": (TerminateOutbound, OPERATION),
    "job.cancel": (JobAction, OPERATION),
    "stocktake.start": (Stocktake, OPERATION),
    "stocktake.observe": (Observe, OPERATION),
    "stocktake.submit": (JobAction, OPERATION),
    "stocktake.approve": (JobAction, REVIEW),
    "stocktake.review": (ReviewStocktake, REVIEW),
    "schedule.create": (Schedule, REVIEW),
    "schedule.disable": (DisableSchedule, REVIEW),
    "alarm.resolve": (AlarmDecision, OPERATION),
    "control": (Control, REVIEW),
    "slot.toggle": (SlotToggle, REVIEW),
    "buffer.toggle": (BufferToggle, REVIEW),
    "outbox.retry": (Retry, REVIEW),
    "intents.sync": (ActionInput, OPERATION),
    "simulator.configure": (Simulator, MANAGE),
    "simulator.buffer": (SimulatedBuffer, MANAGE),
}
