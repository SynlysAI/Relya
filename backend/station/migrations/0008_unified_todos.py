from typing import ClassVar

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """待办支持作业级事项、优先级，并增加盘点复核类型。"""

    dependencies: ClassVar = [("station", "0007_outbound_handoff_review")]

    operations: ClassVar = [
        migrations.AddField(
            model_name="todo",
            name="priority",
            field=models.CharField(
                choices=[("low", "Low"), ("medium", "Medium"), ("high", "High")],
                default="medium",
                max_length=12,
            ),
        ),
        migrations.AlterField(
            model_name="todo",
            name="kind",
            field=models.CharField(
                choices=[("pickup", "Pickup"), ("review", "Review"), ("stocktake", "Stocktake")],
                max_length=12,
            ),
        ),
        migrations.AlterField(
            model_name="todo",
            name="line",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="todos",
                to="station.jobline",
            ),
        ),
        migrations.AddConstraint(
            model_name="todo",
            constraint=models.UniqueConstraint(
                condition=models.Q(("line__isnull", True)),
                fields=("job", "kind"),
                name="station_unique_job_todo",
            ),
        ),
    ]
