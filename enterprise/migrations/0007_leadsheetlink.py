from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("enterprise", "0006_leadassignment_source_index"),
    ]

    operations = [
        migrations.CreateModel(
            name="LeadSheetLink",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("sheet_id", models.CharField(max_length=128)),
                ("row_number", models.PositiveIntegerField()),
                ("sheet_hash", models.CharField(blank=True, max_length=64)),
                ("app_updated_at", models.DateTimeField(blank=True, null=True)),
                ("synced_at", models.DateTimeField(auto_now=True)),
                ("lead", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="sheet_link", to="enterprise.lead")),
            ],
        ),
        migrations.AddConstraint(
            model_name="leadsheetlink",
            constraint=models.UniqueConstraint(fields=("sheet_id", "row_number"), name="enterprise_sheet_row_uniq"),
        ),
    ]
