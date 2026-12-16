from django.db import migrations


def set_hdfc_bank(apps, schema_editor):
    CompanySettings = apps.get_model("company", "CompanySettings")
    CompanySettings.objects.filter(pk=1).update(
        bank_name="HDFC Bank",
        bank_account_name="Kalpana Traders",
        bank_account_number="50200102740671",
        bank_ifsc="HDFC0002845",
        bank_branch="Shop No.1, Ground Floor, 092/A, Kanpur Road, Noida-201306",
    )


def restore_kotak_bank(apps, schema_editor):
    CompanySettings = apps.get_model("company", "CompanySettings")
    CompanySettings.objects.filter(pk=1).update(
        bank_name="Kotak Mahindra Bank",
        bank_account_name="Kalpana Traders",
        bank_account_number="8550172123",
        bank_ifsc="KKBK0005028",
        bank_branch="Harsha Mall, Greater Noida, 201308",
    )


class Migration(migrations.Migration):

    dependencies = [
        ("company", "0003_public_page"),
    ]

    operations = [
        migrations.RunPython(set_hdfc_bank, restore_kotak_bank),
    ]
