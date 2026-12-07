from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("enterprise", "0002_crm_upgrade"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="LeadCall",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("called_at", models.DateTimeField(db_index=True)),
                ("duration_seconds", models.PositiveIntegerField(blank=True, null=True)),
                ("call_type", models.CharField(choices=[("outgoing", "Outgoing"), ("incoming", "Incoming")], default="outgoing", max_length=20)),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("connected", "Connected"),
                            ("not_connected", "Not Connected"),
                            ("busy", "Busy"),
                            ("no_answer", "No Answer"),
                            ("switched_off", "Switched Off"),
                            ("wrong_number", "Wrong Number"),
                            ("interested", "Interested"),
                            ("not_interested", "Not Interested"),
                            ("callback", "Call Back Requested"),
                        ],
                        db_index=True,
                        max_length=30,
                    ),
                ),
                ("notes", models.TextField(blank=True)),
                ("next_follow_up", models.DateTimeField(blank=True, null=True)),
                ("source", models.CharField(choices=[("manual", "Manual log"), ("telephony", "Verified telephony")], default="manual", max_length=20)),
                ("verified", models.BooleanField(default=False)),
                (
                    "employee",
                    models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="lead_calls", to=settings.AUTH_USER_MODEL),
                ),
                (
                    "lead",
                    models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="calls", to="enterprise.lead"),
                ),
            ],
            options={"ordering": ["-called_at"]},
        ),
        migrations.CreateModel(
            name="SalesTarget",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("month", models.DateField()),
                ("lead_target", models.PositiveIntegerField(default=0)),
                ("daily_call_target", models.PositiveIntegerField(default=0)),
                ("connected_call_target", models.PositiveIntegerField(default=0)),
                ("hot_lead_target", models.PositiveIntegerField(default=0)),
                ("followup_target", models.PositiveIntegerField(default=0)),
                ("conversion_target", models.PositiveIntegerField(default=0)),
                ("revenue_target", models.DecimalField(decimal_places=2, default=0, max_digits=14)),
                ("hot_lead_sla_hours", models.PositiveIntegerField(default=24)),
                (
                    "category",
                    models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to="enterprise.businesscategory"),
                ),
                (
                    "employee",
                    models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="sales_targets", to=settings.AUTH_USER_MODEL),
                ),
            ],
            options={"ordering": ["-month", "employee_id"]},
        ),
        migrations.AddIndex(
            model_name="leadcall",
            index=models.Index(fields=["employee", "called_at"], name="enterprise__employe_call_idx"),
        ),
        migrations.AddIndex(
            model_name="leadcall",
            index=models.Index(fields=["lead", "called_at"], name="enterprise__lead_id_call_idx"),
        ),
        migrations.AlterUniqueTogether(
            name="salestarget",
            unique_together={("employee", "month", "category")},
        ),
    ]
