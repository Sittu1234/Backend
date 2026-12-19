from decimal import Decimal

from .models import Category, Product

CATEGORIES = [
    ("EV Scooter", "Electric scooters for dealer supply"),
    ("Lithium Battery", "Lithium-ion packs for EV and inverter"),
    ("LED Battery", "LED inverter, SMF and tubular batteries"),
]

# name, code, category, hsn, unit, gst, price, description
TODAY_PRICE_LIST = [
    (
        "SPARS EV Scooter 60V 28Ah",
        "KT-EV-60-28",
        "EV Scooter",
        "871160",
        "NOS",
        5,
        "62490",
        "60V electric scooter with 28Ah battery, city range model.",
    ),
    (
        "SPARS EV Scooter 60V 32Ah",
        "KT-EV-60-32",
        "EV Scooter",
        "871160",
        "NOS",
        5,
        "68990",
        "60V electric scooter with 32Ah lithium pack.",
    ),
    (
        "SPARS EV Scooter 72V 40Ah",
        "KT-EV-72-40",
        "EV Scooter",
        "871160",
        "NOS",
        5,
        "84990",
        "72V high-range electric scooter with 40Ah lithium pack.",
    ),
    (
        "SPARS EV Cargo Scooter 60V",
        "KT-EV-CG-60",
        "EV Scooter",
        "871160",
        "NOS",
        5,
        "79990",
        "Cargo / loading EV scooter for last-mile delivery.",
    ),
    (
        "Lithium Battery 48V 20Ah",
        "KT-LI-48-20",
        "Lithium Battery",
        "850760",
        "NOS",
        18,
        "14500",
        "48V 20Ah lithium pack for e-scooter / e-rickshaw.",
    ),
    (
        "Lithium Battery 60V 24Ah",
        "KT-LI-60-24",
        "Lithium Battery",
        "850760",
        "NOS",
        18,
        "18500",
        "60V 24Ah lithium battery, BMS protected.",
    ),
    (
        "Lithium Battery 60V 30Ah",
        "KT-LI-60-30",
        "Lithium Battery",
        "850760",
        "NOS",
        18,
        "22500",
        "60V 30Ah lithium battery for EV scooter.",
    ),
    (
        "Lithium Battery 60V 36Ah",
        "KT-LI-60-36",
        "Lithium Battery",
        "850760",
        "NOS",
        18,
        "26800",
        "60V 36Ah lithium battery, longer range pack.",
    ),
    (
        "Lithium Battery 72V 40Ah",
        "KT-LI-72-40",
        "Lithium Battery",
        "850760",
        "NOS",
        18,
        "34500",
        "72V 40Ah lithium battery for high-power EV.",
    ),
    (
        "Lithium Inverter Battery 12.8V 100Ah",
        "KT-LI-INV-100",
        "Lithium Battery",
        "850760",
        "NOS",
        18,
        "28900",
        "12.8V 100Ah lithium battery for home / LED inverter.",
    ),
    (
        "LED Emergency Battery 12V 7Ah SMF",
        "KT-LED-7AH",
        "LED Battery",
        "850710",
        "NOS",
        18,
        "950",
        "12V 7Ah SMF battery for LED emergency lights.",
    ),
    (
        "LED Inverter Battery 12V 26Ah SMF",
        "KT-LED-26AH",
        "LED Battery",
        "850710",
        "NOS",
        18,
        "2850",
        "12V 26Ah SMF battery for LED inverter systems.",
    ),
    (
        "LED Tubular Battery 150Ah",
        "KT-LED-TB-150",
        "LED Battery",
        "850710",
        "NOS",
        18,
        "13500",
        "150Ah tubular battery for LED inverter / home backup.",
    ),
    (
        "LED Tubular Battery 180Ah",
        "KT-LED-TB-180",
        "LED Battery",
        "850710",
        "NOS",
        18,
        "15800",
        "180Ah tubular battery for LED inverter.",
    ),
    (
        "LED Tubular Battery 200Ah",
        "KT-LED-TB-200",
        "LED Battery",
        "850710",
        "NOS",
        18,
        "17800",
        "200Ah tubular battery, heavy backup.",
    ),
]


def price_bucket(category_name):
    name = (category_name or "").lower()
    if "scoot" in name:
        return "Scooty"
    if "cell" in name or "batter" in name or "lithium" in name:
        return "Cells"
    return ""


def today_price_rows():
    """Current Scooty and Cells prices. Full price includes GST."""
    from django.utils import timezone

    today = timezone.localtime().strftime("%d %b %Y")
    buckets = {"Scooty": [], "Cells": []}
    products = Product.objects.filter(is_active=True).select_related("category").order_by("product_name")
    for product in products:
        bucket = price_bucket(product.category.name if product.category_id else "")
        if not bucket:
            continue
        price = Decimal(product.price or 0)
        gst = Decimal(product.gst or 0)
        full = (price * (Decimal("1") + gst / Decimal("100"))).quantize(Decimal("0.01"))
        buckets[bucket].append(
            {
                "id": product.id,
                "date": today,
                "code": product.product_code,
                "product": product.product_name,
                "gst": f"{gst:.2f}",
                "price": f"{price:.2f}",
                "full_price": f"{full:.2f}",
            }
        )
    return today, buckets


def _money(value):
    return Decimal(str(value if value not in (None, "") else 0)).quantize(Decimal("0.01"))


def _full_price(price, gst):
    return (price * (Decimal("1") + gst / Decimal("100"))).quantize(Decimal("0.01"))


def product_code_key(value):
    """Match sheet codes after Sheets drops leading zeros, so 5 still means 005."""
    text = str(value or "").strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    if text.isdigit():
        return text.lstrip("0") or "0"
    return text.casefold()


def _name_key(value):
    return " ".join(str(value or "").split()).casefold()


def product_for_code(code, name=""):
    from .models import Product

    text = str(code or "").strip()
    if not text:
        return None
    exact = Product.objects.filter(product_code=text).first()
    if exact:
        return exact
    key = product_code_key(text)
    matches = [product for product in Product.objects.all() if product_code_key(product.product_code) == key]
    if len(matches) == 1:
        return matches[0]
    wanted = _name_key(name)
    if wanted:
        named = [product for product in matches if _name_key(product.product_name) == wanted]
        if len(named) == 1:
            return named[0]
    return None


def _sheet_day(value):
    from datetime import datetime

    text = str(value or "").strip()
    for fmt in ("%d %b %Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def remember_price(product, on_date, price, gst):
    """Store this day's price only when it is new or different from the previous day."""
    from .models import PriceChange

    price = _money(price)
    gst = _money(gst)
    full = _full_price(price, gst)
    current = PriceChange.objects.filter(product=product, on_date=on_date).first()
    if current:
        if current.price == price and current.gst == gst:
            return "same"
        current.price = price
        current.gst = gst
        current.full_price = full
        current.save(update_fields=["price", "gst", "full_price"])
        return "updated"
    previous = PriceChange.objects.filter(product=product, on_date__lt=on_date).order_by("-on_date").first()
    if previous and previous.price == price and previous.gst == gst:
        return "same"
    PriceChange.objects.create(product=product, on_date=on_date, price=price, gst=gst, full_price=full)
    return "added"


def import_sheet_prices():
    """Copy dated rows already on the Google Sheet into price history. Does not delete rows."""
    from enterprise.google_sheet import SheetError, read_price_history

    try:
        history = read_price_history()
    except SheetError:
        return 0
    copied = 0
    for rows in history.values():
        for row in rows:
            day = _sheet_day(row.get("date"))
            product = product_for_code(row.get("code"), row.get("product"))
            if not day or not product:
                continue
            if remember_price(product, day, row.get("price"), row.get("gst")) != "same":
                copied += 1
    return copied


def capture_changed_prices(on_date=None):
    """Write today's product price when it differs from the last saved day."""
    from django.utils import timezone

    on_date = on_date or timezone.localdate()
    changed = []
    products = Product.objects.filter(is_active=True).select_related("category")
    for product in products:
        bucket = price_bucket(product.category.name if product.category_id else "")
        if not bucket:
            continue
        status = remember_price(product, on_date, product.price, product.gst)
        if status != "same":
            changed.append((product, status))
    return changed


def price_history_rows():
    """Every saved price change, oldest first, grouped for Scooty and Cells."""
    from .models import PriceChange

    if not PriceChange.objects.exists():
        import_sheet_prices()
    capture_changed_prices()
    buckets = {"Scooty": [], "Cells": []}
    changes = PriceChange.objects.select_related("product", "product__category").order_by("on_date", "product__product_name")
    for change in changes:
        bucket = price_bucket(change.product.category.name if change.product.category_id else "")
        if bucket not in buckets:
            continue
        buckets[bucket].append(
            {
                "id": change.product_id,
                "date": change.on_date.strftime("%d %b %Y"),
                "code": change.product.product_code,
                "product": change.product.product_name,
                "gst": f"{change.gst:.2f}",
                "price": f"{change.price:.2f}",
                "full_price": f"{change.full_price:.2f}",
            }
        )
    from django.utils import timezone

    return timezone.localdate().strftime("%d %b %Y"), buckets


def sync_today_price_list():
    cats = {}
    for name, desc in CATEGORIES:
        obj, _ = Category.objects.get_or_create(name=name, defaults={"description": desc})
        if not obj.description:
            obj.description = desc
            obj.save(update_fields=["description"])
        cats[name] = obj

    created = 0
    updated = 0
    for name, code, cat, hsn, unit, gst, price, desc in TODAY_PRICE_LIST:
        obj, was_created = Product.objects.update_or_create(
            product_code=code,
            defaults={
                "product_name": name,
                "category": cats[cat],
                "hsn_code": hsn,
                "unit": unit,
                "gst": Decimal(str(gst)),
                "price": Decimal(price),
                "description": desc,
                "is_active": True,
            },
        )
        if was_created:
            created += 1
        else:
            updated += 1
    return {"created": created, "updated": updated, "total": created + updated}
