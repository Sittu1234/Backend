from django.db import migrations, models


def ensure_source_index(apps, schema_editor):
    LeadAssignment = apps.get_model("enterprise", "LeadAssignment")
    table = LeadAssignment._meta.db_table
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        constraints = connection.introspection.get_constraints(cursor, table)
    for info in constraints.values():
        columns = list(info.get("columns") or [])
        if info.get("index") and columns == ["source"]:
            return
    schema_editor.add_index(
        LeadAssignment,
        models.Index(fields=["source"], name="enterprise_la_source_idx"),
    )


def drop_named_source_index(apps, schema_editor):
    LeadAssignment = apps.get_model("enterprise", "LeadAssignment")
    table = LeadAssignment._meta.db_table
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        constraints = connection.introspection.get_constraints(cursor, table)
    if "enterprise_la_source_idx" not in constraints:
        return
    schema_editor.remove_index(
        LeadAssignment,
        models.Index(fields=["source"], name="enterprise_la_source_idx"),
    )


class Migration(migrations.Migration):
    """Create LeadAssignment.source index after 0004 DML has committed.

    Idempotent: skips CREATE INDEX if 0004 originally applied with db_index=True.
    """

    dependencies = [
        ("enterprise", "0005_sales_target_kpi_fields"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(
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
                        db_index=True,
                        default="manual",
                        max_length=20,
                    ),
                ),
            ],
            database_operations=[
                migrations.RunPython(ensure_source_index, drop_named_source_index),
            ],
        ),
    ]
