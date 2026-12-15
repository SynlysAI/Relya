from typing import ClassVar

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """plane-material.v1 契约层：站端绑定、条码批次绑定、意图来源与回执模式。"""

    dependencies: ClassVar = [("station", "0008_unified_todos")]

    operations: ClassVar = [
        migrations.AddField(
            model_name="station",
            name="plane_location_id",
            field=models.CharField(blank=True, max_length=128),
        ),
        migrations.AddField(
            model_name="station",
            name="plane_station_id",
            field=models.CharField(blank=True, max_length=128),
        ),
        migrations.AlterField(
            model_name="outbox",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Pending"),
                    ("retry", "Retry"),
                    ("delivered", "Delivered"),
                    ("dead_letter", "Dead Letter"),
                    ("local", "Local"),
                ],
                default="pending",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="intent",
            name="external_id",
            field=models.CharField(blank=True, max_length=128),
        ),
        migrations.AddField(
            model_name="intent",
            name="source",
            field=models.CharField(
                choices=[("simulated", "Simulated"), ("plane", "Plane")],
                default="simulated",
                max_length=12,
            ),
        ),
        migrations.AddField(
            model_name="intent",
            name="status",
            field=models.CharField(
                choices=[("issued", "Issued"), ("revoked", "Revoked")],
                default="issued",
                max_length=12,
            ),
        ),
        migrations.AddField(
            model_name="intent",
            name="synced_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddConstraint(
            model_name="intent",
            constraint=models.UniqueConstraint(
                condition=~models.Q(external_id=""),
                fields=("station", "external_id"),
                name="station_unique_intent_external",
            ),
        ),
        migrations.AddField(
            model_name="deliveryreceipt",
            name="digest",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="deliveryreceipt",
            name="mode",
            field=models.CharField(
                choices=[("simulated", "Simulated"), ("plane", "Plane")],
                default="simulated",
                max_length=12,
            ),
        ),
        migrations.AddField(
            model_name="deliveryreceipt",
            name="response",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="deliveryreceipt",
            name="replayed",
            field=models.BooleanField(default=False),
        ),
        migrations.CreateModel(
            name="MaterialBinding",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("barcode", models.CharField(max_length=120)),
                ("lot_id", models.CharField(max_length=128)),
                ("unit", models.CharField(default="EA", max_length=32)),
                ("quantity", models.DecimalField(decimal_places=6, default=1, max_digits=12)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "station",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="bindings",
                        to="station.station",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("station", "barcode"), name="station_unique_binding"
                    )
                ]
            },
        ),
    ]
