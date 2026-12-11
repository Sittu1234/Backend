"""Phase 4 KPI engine — actual CRM and sales records only.

Revenue rules (documented field usage):
- Confirmed sale: invoices.ProformaInvoice.status == invoiced (tax invoice posted).
- Draft, sent, accepted, expired and cancelled invoices are excluded.
- Net sales = grand_total - gst_amount (GST excluded). Discount is already
  applied inside grand_total via ProformaInvoice.recalculate().
- Collections: enterprise.Payment.amount on received_on (no payment status field).
- Outstanding: ProformaInvoice.balance_due on invoiced records
  (grand_total - advance_received).
- Credit notes / refunds: no model exists — not included.
- CounsellingAdmission has no fee/payment fields — counselling collections
  are not invented.
- Attribution: invoice.customer_id == Lead.converted_dealer_id via LeadConversion.
  Responsible employee = LeadConversion.converted_by, else lead.assigned_to at
  conversion record time. Invoices without that link are unattributed.
- expected_budget stays a CRM estimate and is never used as actual revenue.
"""

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from accounts.models import User
from enterprise.crm_schema import PRODUCT_SLUGS
from enterprise.models import Lead, LeadAssignment, LeadCall, LeadConversion, LeadFollowUp, Payment, SalesTarget
from invoices.models import ProformaInvoice

CONNECTED_OUTCOME = LeadCall.Outcome.CONNECTED
CONTACT_OUTCOMES = {
    LeadCall.Outcome.CONNECTED,
    LeadCall.Outcome.INTERESTED,
    LeadCall.Outcome.NOT_INTERESTED,
    LeadCall.Outcome.CALLBACK,
}
OPEN_STATUSES = ["new", "contacted", "follow_up", "interested", "negotiation"]
CONFIRMED_INVOICE = ProformaInvoice.Status.INVOICED
DEFAULT_WEIGHTS = {"leads": 25, "calls": 25, "followups": 25, "revenue": 25}

REVENUE_NOTES = {
    "actual_sales_field": "ProformaInvoice.grand_total - gst_amount",
    "actual_sales_status": "invoiced (tax invoice)",
    "excluded_statuses": ["draft", "sent", "accepted", "expired", "cancelled"],
    "collections_field": "Payment.amount / received_on",
    "outstanding_field": "ProformaInvoice.balance_due on invoiced records",
    "credit_notes": "not supported — no credit-note or refund model",
    "counselling_fees": "not supported — CounsellingAdmission has no payment fields",
    "attribution": "LeadConversion.dealer_id = invoice.customer_id; employee = converted_by or lead.assigned_to",
}


def money(value):
    return float(Decimal(str(value or 0)).quantize(Decimal("0.01")))


def achievement_pct(actual, target):
    try:
        t = float(target or 0)
    except (TypeError, ValueError):
        t = 0
    if t <= 0:
        return None
    try:
        a = float(actual or 0)
    except (TypeError, ValueError):
        a = 0
    return round((a / t) * 100, 1)


def kpi_weights():
    try:
        from company.models import CompanySettings

        s = CompanySettings.get_solo()
        weights = {
            "leads": int(getattr(s, "kpi_weight_leads", 25) or 25),
            "calls": int(getattr(s, "kpi_weight_calls", 25) or 25),
            "followups": int(getattr(s, "kpi_weight_followups", 25) or 25),
            "revenue": int(getattr(s, "kpi_weight_revenue", 25) or 25),
        }
        if sum(weights.values()) <= 0:
            return dict(DEFAULT_WEIGHTS)
        return weights
    except Exception:
        return dict(DEFAULT_WEIGHTS)


def combined_score(parts, weights=None):
    weights = weights or kpi_weights()
    total_w = 0
    acc = 0
    used = []
    for key in ("leads", "calls", "followups", "revenue"):
        pct = parts.get(key)
        w = weights.get(key) or 0
        if pct is None or w <= 0:
            continue
        acc += float(pct) * w
        total_w += w
        used.append(f"{key} {w}%")
    if total_w <= 0:
        return None, "No combined score: set monthly targets. Weights apply only to KPIs with a target."
    formula = " + ".join(used) + f" (weights / {total_w})"
    return round(acc / total_w, 1), formula


def request_dates(request):
    return request.query_params.get("date_from") or "", request.query_params.get("date_to") or ""


def apply_dates(qs, field, date_from, date_to):
    if date_from:
        qs = qs.filter(**{f"{field}__date__gte": date_from})
    if date_to:
        qs = qs.filter(**{f"{field}__date__lte": date_to})
    return qs


def month_bounds(d=None):
    d = d or timezone.localdate()
    start = d.replace(day=1)
    end = d.replace(day=monthrange(d.year, d.month)[1])
    return start, end


def working_days(start, end):
    """Weekdays minus CompanyEvent holidays. Does not assume every calendar day is a working day."""
    if not start or not end or end < start:
        return 0
    holidays = set()
    try:
        from company.models import CompanyEvent

        events = CompanyEvent.objects.filter(kind=CompanyEvent.Kind.HOLIDAY, is_active=True)
        for ev in events:
            a = ev.date
            b = ev.end_date or ev.date
            cur = a
            while cur <= b:
                holidays.add(cur)
                cur += timedelta(days=1)
    except Exception:
        pass
    n = 0
    cur = start
    while cur <= end:
        if cur.weekday() < 5 and cur not in holidays:
            n += 1
        cur += timedelta(days=1)
    return n


def target_for(emp, month=None, category_id=None):
    m = month or month_bounds()[0]
    if hasattr(m, "replace"):
        m = m.replace(day=1)
    qs = SalesTarget.objects.filter(employee=emp, month=m)
    if category_id:
        hit = qs.filter(category_id=category_id).first()
        if hit:
            return hit
    return qs.filter(category__isnull=True).first() or qs.first()


def monthly_call_target(tgt, month_date=None):
    if not tgt:
        return 0
    monthly = int(getattr(tgt, "call_target", 0) or 0)
    if monthly:
        return monthly
    daily = int(tgt.daily_call_target or 0)
    if not daily:
        return 0
    start, end = month_bounds(month_date or tgt.month)
    days = working_days(start, end) or 1
    return daily * days


def conversion_employee_id(conv):
    if conv.converted_by_id:
        return conv.converted_by_id
    return conv.lead.assigned_to_id if conv.lead_id else None


def dealer_attribution_map():
    """customer_id -> (employee_id, lead_id, category_slug). First conversion wins."""
    mapping = {}
    qs = (
        LeadConversion.objects.filter(kind=LeadConversion.Kind.DEALER, dealer_id__isnull=False)
        .select_related("lead", "lead__category")
        .order_by("created_at", "id")
    )
    for conv in qs:
        if conv.dealer_id in mapping:
            continue
        mapping[conv.dealer_id] = {
            "employee_id": conversion_employee_id(conv),
            "lead_id": conv.lead_id,
            "category_slug": conv.lead.category.slug if conv.lead and conv.lead.category_id else "",
            "conversion_id": conv.id,
        }
    return mapping


def confirmed_invoices(date_from="", date_to=""):
    qs = ProformaInvoice.objects.filter(status=CONFIRMED_INVOICE).exclude(tax_invoice_number__isnull=True).exclude(
        tax_invoice_number=""
    )
    if date_from:
        qs = qs.filter(tax_invoice_date__gte=date_from)
    if date_to:
        qs = qs.filter(tax_invoice_date__lte=date_to)
    return qs


def invoice_net(inv):
    return Decimal(inv.grand_total or 0) - Decimal(inv.gst_amount or 0)


def finance_for_employee(emp_id, date_from="", date_to="", category_slug="", mapping=None):
    mapping = mapping if mapping is not None else dealer_attribution_map()
    sales = Decimal("0")
    outstanding = Decimal("0")
    attributed_invoice_ids = set()
    for inv in confirmed_invoices(date_from, date_to).only(
        "id", "customer_id", "grand_total", "gst_amount", "advance_received"
    ):
        info = mapping.get(inv.customer_id)
        if not info or info["employee_id"] != emp_id:
            continue
        if category_slug and info["category_slug"] != category_slug:
            continue
        sales += invoice_net(inv)
        remaining = Decimal(inv.grand_total or 0) - Decimal(inv.advance_received or 0)
        if remaining < 0:
            remaining = Decimal("0")
        outstanding += remaining
        attributed_invoice_ids.add(inv.id)

    pay_qs = Payment.objects.all()
    if date_from:
        pay_qs = pay_qs.filter(received_on__gte=date_from)
    if date_to:
        pay_qs = pay_qs.filter(received_on__lte=date_to)
    collections = Decimal("0")
    for p in pay_qs.select_related("invoice"):
        customer_id = p.customer_id
        if p.invoice_id:
            customer_id = p.invoice.customer_id or customer_id
        info = mapping.get(customer_id)
        if not info or info["employee_id"] != emp_id:
            continue
        if category_slug and info["category_slug"] != category_slug:
            continue
        collections += Decimal(p.amount or 0)

    return {
        "actual_revenue": money(sales),
        "collections": money(collections),
        "outstanding": money(outstanding),
        "invoice_count": len(attributed_invoice_ids),
    }


def unattributed_finance(date_from="", date_to=""):
    mapping = dealer_attribution_map()
    sales = Decimal("0")
    count = 0
    for inv in confirmed_invoices(date_from, date_to).only("id", "customer_id", "grand_total", "gst_amount"):
        info = mapping.get(inv.customer_id)
        if info and info["employee_id"]:
            continue
        sales += invoice_net(inv)
        count += 1
    return {"actual_revenue": money(sales), "invoice_count": count}


def assigned_lead_ids(emp, date_from="", date_to="", category_slug=""):
    if emp.role == User.Role.DIGITAL_MARKETING:
        qs = Lead.objects.filter(is_deleted=False, created_by=emp)
        if category_slug:
            qs = qs.filter(category__slug=category_slug)
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        return list(qs.values_list("id", flat=True))
    if not date_from and not date_to:
        qs = Lead.objects.filter(is_deleted=False, assigned_to=emp)
        if category_slug:
            qs = qs.filter(category__slug=category_slug)
        return list(qs.values_list("id", flat=True))
    qs = LeadAssignment.objects.filter(assigned_to=emp, lead__is_deleted=False)
    if category_slug:
        qs = qs.filter(lead__category__slug=category_slug)
    qs = apply_dates(qs, "created_at", date_from, date_to)
    return list(qs.values_list("lead_id", flat=True).distinct())


def new_assigned_count(emp, date_from="", date_to="", category_slug=""):
    qs = LeadAssignment.objects.filter(assigned_to=emp, lead__is_deleted=False, previous_user__isnull=True)
    if category_slug:
        qs = qs.filter(lead__category__slug=category_slug)
    qs = apply_dates(qs, "created_at", date_from, date_to)
    return qs.values("lead_id").distinct().count()


def leads_kpi(emp, date_from="", date_to="", category_slug=""):
    ids = assigned_lead_ids(emp, date_from, date_to, category_slug)
    hist = Lead.objects.filter(id__in=ids) if ids else Lead.objects.none()
    current = Lead.objects.filter(is_deleted=False, assigned_to=emp)
    if emp.role == User.Role.DIGITAL_MARKETING:
        current = Lead.objects.filter(is_deleted=False, created_by=emp)
    if category_slug:
        current = current.filter(category__slug=category_slug)
    assigned = hist.count() if (date_from or date_to) else current.count()
    if not date_from and not date_to:
        hist = current
        assigned = current.count()
    won = hist.filter(status=Lead.Status.WON).count()
    lost = hist.filter(status=Lead.Status.LOST).count()
    pending = hist.filter(status__in=OPEN_STATUSES).count()
    return {
        "assigned": assigned,
        "current_assigned": current.count(),
        "new_assigned": new_assigned_count(emp, date_from, date_to, category_slug) if (date_from or date_to) else assigned,
        "contacted": hist.filter(status=Lead.Status.CONTACTED).count(),
        "interested": hist.filter(status=Lead.Status.INTERESTED).count(),
        "negotiation": hist.filter(status=Lead.Status.NEGOTIATION).count(),
        "won": won,
        "lost": lost,
        "pending": pending,
        "conversion_rate": round((won / assigned) * 100, 1) if assigned else 0,
    }


def calls_kpi(emp, date_from="", date_to="", category_slug=""):
    qs = LeadCall.objects.filter(employee=emp)
    if category_slug:
        qs = qs.filter(lead__category__slug=category_slug)
    qs = apply_dates(qs, "called_at", date_from, date_to)
    total = qs.count()
    logged = qs.exclude(duration_seconds=None)
    duration = logged.aggregate(s=Sum("duration_seconds"))["s"]
    logged_n = logged.count()
    daily = list(
        qs.annotate(day=TruncDate("called_at"))
        .values("day")
        .annotate(
            total=Count("id"),
            connected=Count("id", filter=Q(outcome=CONNECTED_OUTCOME)),
        )
        .order_by("day")
    )
    return {
        "total_calls": total,
        "connected_calls": qs.filter(outcome=CONNECTED_OUTCOME).count(),
        "not_connected_calls": qs.filter(outcome=LeadCall.Outcome.NOT_CONNECTED).count(),
        "busy_calls": qs.filter(outcome=LeadCall.Outcome.BUSY).count(),
        "no_answer_calls": qs.filter(outcome=LeadCall.Outcome.NO_ANSWER).count(),
        "interested_calls": qs.filter(outcome=LeadCall.Outcome.INTERESTED).count(),
        "callback_calls": qs.filter(outcome=LeadCall.Outcome.CALLBACK).count(),
        "call_duration_seconds": duration,
        "avg_duration_seconds": round(duration / logged_n) if duration and logged_n else None,
        "duration_logged_count": logged_n,
        "daily": [{"date": str(r["day"]), "total": r["total"], "connected": r["connected"]} for r in daily],
        "manual_log_note": "CRM calls are manually logged. Duration is stored only when entered.",
    }


def followups_kpi(emp, date_from="", date_to="", category_slug=""):
    today = timezone.localdate()
    qs = LeadFollowUp.objects.filter(assigned_to=emp)
    if category_slug:
        qs = qs.filter(lead__category__slug=category_slug)
    scheduled = apply_dates(qs, "due_at", date_from, date_to)
    completed_qs = qs.filter(is_done=True)
    if date_from or date_to:
        completed_qs = apply_dates(completed_qs, "completed_at", date_from, date_to)
        # Completed rows without timestamp: count once via updated_at in range.
        missing_ts = qs.filter(is_done=True, completed_at__isnull=True)
        missing_ts = apply_dates(missing_ts, "updated_at", date_from, date_to)
        completed_ids = set(completed_qs.values_list("id", flat=True)) | set(missing_ts.values_list("id", flat=True))
        completed = len(completed_ids)
    else:
        completed = completed_qs.distinct().count()
    pending = scheduled.filter(is_done=False, due_at__date__gte=today).count()
    overdue = scheduled.filter(is_done=False, due_at__date__lt=today).count()
    today_count = scheduled.filter(due_at__date=today).count()
    missed = overdue
    total = scheduled.count()
    return {
        "total_followups": total,
        "completed_followups": completed,
        "pending_followups": pending,
        "overdue_followups": overdue,
        "today_followups": today_count,
        "missed_followups": missed,
        "completion_rate": round((completed / total) * 100, 1) if total else 0,
    }


def category_slice(emp, date_from, date_to, mapping=None):
    mapping = mapping if mapping is not None else dealer_attribution_map()
    out = {}
    for slug in PRODUCT_SLUGS:
        leads = leads_kpi(emp, date_from, date_to, slug)
        calls = calls_kpi(emp, date_from, date_to, slug)
        fus = followups_kpi(emp, date_from, date_to, slug)
        fin = finance_for_employee(emp.id, date_from, date_to, slug, mapping=mapping)
        out[slug] = {
            "assigned": leads["assigned"],
            "won": leads["won"],
            "lost": leads["lost"],
            "conversion_rate": leads["conversion_rate"],
            "total_calls": calls["total_calls"],
            "connected_calls": calls["connected_calls"],
            "followups": fus["total_followups"],
            "completed_followups": fus["completed_followups"],
            "actual_revenue": fin["actual_revenue"],
            "collections": fin["collections"],
        }
    return out


def expected_budget_total(emp, date_from="", date_to="", category_slug=""):
    ids = assigned_lead_ids(emp, date_from, date_to, category_slug)
    qs = Lead.objects.filter(id__in=ids, status=Lead.Status.WON) if ids else Lead.objects.none()
    total = Decimal("0")
    for raw in qs.values_list("expected_budget", flat=True):
        digits = "".join(ch for ch in str(raw or "") if ch.isdigit() or ch == ".")
        if digits:
            try:
                total += Decimal(digits)
            except Exception:
                pass
    return money(total)


def build_employee_kpi(emp, request):
    date_from, date_to = request_dates(request)
    slug = request.query_params.get("category_slug") or ""
    category_id = None
    if slug:
        from enterprise.models import BusinessCategory

        cat = BusinessCategory.objects.filter(slug=slug).first()
        category_id = cat.id if cat else None
    month = None
    if date_to:
        try:
            y, m, *_ = str(date_to).split("-")
            month = date(int(y), int(m), 1)
        except (ValueError, TypeError):
            month = None
    tgt = target_for(emp, month=month, category_id=category_id)
    mapping = dealer_attribution_map()
    leads = leads_kpi(emp, date_from, date_to, slug)
    calls = calls_kpi(emp, date_from, date_to, slug)
    fus = followups_kpi(emp, date_from, date_to, slug)
    fin = finance_for_employee(emp.id, date_from, date_to, slug, mapping=mapping)
    lead_target = int(tgt.lead_target) if tgt else 0
    call_target = monthly_call_target(tgt, month)
    connected_target = int(tgt.connected_call_target) if tgt else 0
    followup_target = int(tgt.followup_target) if tgt else 0
    revenue_target = money(tgt.revenue_target) if tgt else 0
    collection_target = money(getattr(tgt, "collection_target", 0) or 0) if tgt else 0
    lead_ach = achievement_pct(leads["assigned"], lead_target)
    call_ach = achievement_pct(calls["total_calls"], call_target)
    fu_ach = achievement_pct(fus["completed_followups"], followup_target)
    rev_ach = achievement_pct(fin["actual_revenue"], revenue_target)
    weights = kpi_weights()
    combined, formula = combined_score(
        {"leads": lead_ach, "calls": call_ach, "followups": fu_ach, "revenue": rev_ach},
        weights,
    )
    expected = expected_budget_total(emp, date_from, date_to, slug)
    period_start = tgt.period_start.isoformat() if tgt and getattr(tgt, "period_start", None) else None
    period_end = tgt.period_end.isoformat() if tgt and getattr(tgt, "period_end", None) else None
    return {
        "leads": leads,
        "calls": calls,
        "followups": fus,
        "finance": {
            **fin,
            "expected_budget_total": expected,
            "expected_budget_label": "Expected Budget",
            "revenue_label": "Actual Sales (excl. GST)",
            "revenue_is_actual": True,
            "notes": REVENUE_NOTES,
        },
        "targets": {
            "lead_target": lead_target,
            "call_target": call_target,
            "daily_call_target": int(tgt.daily_call_target) if tgt else 0,
            "connected_call_target": connected_target,
            "followup_target": followup_target,
            "conversion_target": int(tgt.conversion_target) if tgt else 0,
            "revenue_target": revenue_target,
            "collection_target": collection_target,
            "period_start": period_start,
            "period_end": period_end,
            "working_days_basis": "Weekdays excluding CompanyEvent holidays",
        },
        "achievement": {
            "leads": lead_ach,
            "calls": call_ach,
            "followups": fu_ach,
            "revenue": rev_ach,
            "collections": achievement_pct(fin["collections"], collection_target),
            "combined": combined,
            "combined_formula": formula,
            "weights": weights,
            "na_means": "Zero or missing target is N/A, never auto-100%.",
        },
        "by_category": category_slice(emp, date_from, date_to, mapping=mapping) if not slug else None,
    }
