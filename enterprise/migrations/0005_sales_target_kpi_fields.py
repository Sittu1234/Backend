from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("enterprise", "0004_assignment_tracking"),
    ]

    operations = [
        migrations.AddField(
            model_name="salestarget",
            name="call_target",
            field=models.PositiveIntegerField(default=0, help_text="Monthly total calls target"),
        ),
        migrations.AddField(
            model_name="salestarget",
            name="collection_target",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=14),
        ),
        migrations.AddField(
            model_name="salestarget",
            name="period_start",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="salestarget",
            name="period_end",
            field=models.DateField(blank=True, null=True),
        ),
    ]
