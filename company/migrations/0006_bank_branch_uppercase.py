from django.db import migrations


BRANCH = "SHOP NO.2, GROUND FLOOR, SECTOR OMEGA-1/P2, OPP AWHO, GREATER NOIDA - 201306, UTTAR PRADESH"
PREVIOUS = "Shop No.2, Ground Floor, sector omega-1/P2, opp AWHO, GREATER NOIDA - 201306, UTTAR Pradesh"


def set_branch(apps, schema_editor):
    CompanySettings = apps.get_model("company", "CompanySettings")
    CompanySettings.objects.filter(pk=1).update(bank_branch=BRANCH)


def restore_branch(apps, schema_editor):
    CompanySettings = apps.get_model("company", "CompanySettings")
    CompanySettings.objects.filter(pk=1).update(bank_branch=PREVIOUS)


class Migration(migrations.Migration):

    dependencies = [
        ("company", "0005_bank_branch_greater_noida"),
    ]

    operations = [
        migrations.RunPython(set_branch, restore_branch),
    ]
