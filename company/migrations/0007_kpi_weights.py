from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("company", "0006_bank_branch_uppercase"),
    ]

    operations = [
        migrations.AddField(
            model_name="companysettings",
            name="kpi_weight_leads",
            field=models.PositiveSmallIntegerField(default=25),
        ),
        migrations.AddField(
            model_name="companysettings",
            name="kpi_weight_calls",
            field=models.PositiveSmallIntegerField(default=25),
        ),
        migrations.AddField(
            model_name="companysettings",
            name="kpi_weight_followups",
            field=models.PositiveSmallIntegerField(default=25),
        ),
        migrations.AddField(
            model_name="companysettings",
            name="kpi_weight_revenue",
            field=models.PositiveSmallIntegerField(default=25),
        ),
    ]
