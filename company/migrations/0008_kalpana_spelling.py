from django.db import migrations


def _fix(value):
    if not isinstance(value, str) or not value:
        return value
    return value.replace("KALPNA", "KALPANA").replace("Kalpna", "Kalpana").replace("kalpna", "kalpana")


def fix_spelling(apps, schema_editor):
    CompanySettings = apps.get_model("company", "CompanySettings")
    settings_fields = (
        "company_name",
        "bank_account_name",
        "default_terms",
        "email_template",
        "whatsapp_template",
        "tagline",
        "address",
    )
    for row in CompanySettings.objects.all():
        changed = []
        for field in settings_fields:
            new = _fix(getattr(row, field))
            if new != getattr(row, field):
                setattr(row, field, new)
                changed.append(field)
        if changed:
            row.save(update_fields=changed)

    PublicPage = apps.get_model("company", "PublicPage")
    page_fields = (
        "hero_kicker",
        "hero_title",
        "hero_body",
        "about_kicker",
        "about_title",
        "about_body",
        "products_kicker",
        "products_title",
        "careers_kicker",
        "careers_title",
        "careers_body",
    )
    for row in PublicPage.objects.all():
        changed = []
        for field in page_fields:
            new = _fix(getattr(row, field))
            if new != getattr(row, field):
                setattr(row, field, new)
                changed.append(field)
        if changed:
            row.save(update_fields=changed)

    CompanyEvent = apps.get_model("company", "CompanyEvent")
    for row in CompanyEvent.objects.all():
        changed = []
        for field in ("title", "description"):
            new = _fix(getattr(row, field))
            if new != getattr(row, field):
                setattr(row, field, new)
                changed.append(field)
        if changed:
            row.save(update_fields=changed)

    OfficeLocation = apps.get_model("attendance", "OfficeLocation")
    for row in OfficeLocation.objects.all():
        changed = []
        for field in ("name", "address"):
            new = _fix(getattr(row, field))
            if new != getattr(row, field):
                setattr(row, field, new)
                changed.append(field)
        if changed:
            row.save(update_fields=changed)


class Migration(migrations.Migration):

    dependencies = [
        ("company", "0007_kpi_weights"),
        ("attendance", "0002_gps_attendance"),
    ]

    operations = [
        migrations.RunPython(fix_spelling, migrations.RunPython.noop),
    ]
