from typing import ClassVar

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """定时盘点计划记录最近一次到期的触发结果，便于页面展示延期与失败原因。"""

    dependencies: ClassVar = [("station", "0009_plane_material_contract")]

    operations: ClassVar = [
        migrations.AddField(
            model_name="countschedule",
            name="last_attempt_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="countschedule",
            name="last_result",
            field=models.CharField(
                blank=True,
                choices=[("started", "Started"), ("deferred_busy", "Deferred Busy"), ("failed", "Failed")],
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="countschedule",
            name="last_detail",
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.AddField(
            model_name="countschedule",
            name="last_job",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="schedules",
                to="station.job",
            ),
        ),
    ]
