from django.db import migrations, models


def backfill_assignment_history(apps, schema_editor):
    Lead = apps.get_model("enterprise", "Lead")
    LeadAssignment = apps.get_model("enterprise", "LeadAssignment")
    rows = []
    for lead in Lead.objects.filter(assigned_to_id__isnull=False).iterator():
        if not lead.assigned_at:
            lead.assigned_at = lead.created_at
            lead.save(update_fields=["assigned_at"])
        if LeadAssignment.objects.filter(lead_id=lead.id).exists():
            continue
        rows.append(
            LeadAssignment(
                lead=lead,
                previous_user=None,
                assigned_to_id=lead.assigned_to_id,
                assigned_by_id=lead.created_by_id,
                remarks="Backfilled from existing assignment",
                source="manual",
                created_at=lead.created_at,
                updated_at=lead.updated_at or lead.created_at,
            )
        )
        if len(rows) >= 500:
            LeadAssignment.objects.bulk_create(rows)
            rows = []
    if rows:
        LeadAssignment.objects.bulk_create(rows)


def noop(apps, schema_editor):
    return None


class Migration(migrations.Migration):

    dependencies = [
        ("enterprise", "0003_sales_performance"),
    ]

    operations = [
        migrations.AddField(
            model_name="lead",
            name="assigned_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        # db_index is added in 0006. PostgreSQL cannot CREATE INDEX on
        # enterprise_leadassignment in the same transaction as ADD COLUMN
        # with a default (row backfill fires FK triggers).
        migrations.AddField(
            model_name="leadassignment",
            name="source",
            field=models.CharField(
                choices=[
                    ("manual", "Manual / reassignment"),
                    ("self", "Self-assignment on create"),
                    ("bulk", "Bulk assignment"),
                    ("import", "Excel / bulk import"),
                    ("auto_rule", "Automatic assignment rule"),
                ],
                default="manual",
                max_length=20,
            ),
        ),
        migrations.RunPython(backfill_assignment_history, noop),
    ]
