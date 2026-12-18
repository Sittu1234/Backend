from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("enterprise", "0007_leadsheetlink"),
    ]

    operations = [
        migrations.AddField(
            model_name="leadsheetlink",
            name="tab_name",
            field=models.CharField(default="Leads", max_length=100),
        ),
        migrations.RemoveConstraint(
            model_name="leadsheetlink",
            name="enterprise_sheet_row_uniq",
        ),
        migrations.AddConstraint(
            model_name="leadsheetlink",
            constraint=models.UniqueConstraint(fields=("sheet_id", "tab_name", "row_number"), name="enterprise_sheet_tab_row_uniq"),
        ),
    ]
