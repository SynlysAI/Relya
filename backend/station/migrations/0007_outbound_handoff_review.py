import uuid
from typing import ClassVar

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """记录到达事实、逐行复核决策和按作业行去重的人工待办。"""

    dependencies: ClassVar = [("station", "0006_resume_legacy_intake")]

    operations: ClassVar = [
        migrations.AddField(
            model_name="jobline",
            name="arrived_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="observation",
            name="decision",
            field=models.CharField(blank=True, max_length=12),
        ),
        migrations.AddField(
            model_name="observation",
            name="read_failed",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="observation",
            name="reason",
            field=models.CharField(blank=True, max_length=120),
        ),
        migrations.AddField(
            model_name="observation",
            name="reviewed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="observation",
            name="reviewed_by",
            field=models.CharField(blank=True, max_length=150),
        ),
        migrations.CreateModel(
            name="Todo",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[("pickup", "Pickup"), ("review", "Review")], max_length=12
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[("open", "Open"), ("done", "Done")], default="open", max_length=12
                    ),
                ),
                ("message", models.CharField(max_length=240)),
                ("decision", models.CharField(blank=True, max_length=24)),
                ("resolved_by", models.CharField(blank=True, max_length=150)),
                ("resolved_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "job",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="todos",
                        to="station.job",
                    ),
                ),
                (
                    "line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="todos",
                        to="station.jobline",
                    ),
                ),
                (
                    "station",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="todos",
                        to="station.station",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("line", "kind"), name="station_unique_line_todo"
                    )
                ]
            },
        ),
    ]
