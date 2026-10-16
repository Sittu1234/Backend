from django.db import migrations


BRANCH = "SHOP NO.2, GROUND FLOOR, SECTOR OMEGA-1/P2, OPP AWHO, GREATER NOIDA - 201306, UTTAR PRADESH"
PREVIOUS = "Shop No.1, Ground Floor, 092/A, Kanpur Road, Noida-201306"


def set_branch(apps, schema_editor):
    CompanySettings = apps.get_model("company", "CompanySettings")
    CompanySettings.objects.filter(pk=1).update(bank_branch=BRANCH)


def restore_branch(apps, schema_editor):
    CompanySettings = apps.get_model("company", "CompanySettings")
    CompanySettings.objects.filter(pk=1).update(bank_branch=PREVIOUS)


class Migration(migrations.Migration):

    dependencies = [
        ("company", "0004_hdfc_bank_details"),
    ]

    operations = [
        migrations.RunPython(set_branch, restore_branch),
    ]
