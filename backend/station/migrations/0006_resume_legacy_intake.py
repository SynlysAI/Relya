from typing import ClassVar

from django.db import migrations


def migrate_active_receipts(apps, schema_editor):
    """旧版等待确认的作业尚未移动板料，重新交给模拟器回报。"""
    Job = apps.get_model("station", "Job")
    JobLine = apps.get_model("station", "JobLine")
    alias = schema_editor.connection.alias
    active_jobs = Job.objects.using(alias).filter(
        kind__in=("inbound", "return"), status__in=("pending", "awaiting_confirmation"),
    )
    lines = JobLine.objects.using(alias).filter(job__in=active_jobs)
    for line in lines.filter(job__kind="return").select_related("job").iterator():
        source = JobLine.objects.using(alias).filter(
            job__station_id=line.job.station_id,
            job__kind__in=("outbound", "return"),
            job__created_at__lt=line.job.created_at,
            barcode=line.barcode,
            status="completed",
        ).select_related("job").order_by("-job__created_at", "-job_id").first()
        if source and source.job.kind == "outbound" and source.job.reference == line.job.reference:
            line.source_line_id = source.pk
            line.save(update_fields=["source_line"], using=alias)
    lines.filter(status="awaiting_confirmation").update(status="pending")
    active_jobs.filter(status="awaiting_confirmation").update(status="pending")


class Migration(migrations.Migration):
    dependencies: ClassVar = [("station", "0005_intake_return_source")]
    operations: ClassVar = [
        migrations.RunPython(migrate_active_receipts, migrations.RunPython.noop),
    ]
