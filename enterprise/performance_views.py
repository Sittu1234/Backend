import re
from datetime import timedelta

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.models import User
from accounts.permissions import CanManageLeads, IsInternalUser

from .crm_schema import PRODUCT_SLUGS
from .crm_views import _excel, assert_lead_in_scope, log_activity_row, scoped_leads
from .kpi import (
    CONNECTED_OUTCOME,
    CONTACT_OUTCOMES,
    REVENUE_NOTES,
    assigned_lead_ids,
    build_employee_kpi,
    kpi_weights,
    unattributed_finance,
)
from .models import Department, Lead, LeadActivity, LeadAssignment, LeadCall, LeadFollowUp, SalesTarget
from .notify import notify

CONNECTED = {CONNECTED_OUTCOME}
OPEN_STATUSES = ["new", "contacted", "follow_up", "interested", "negotiation"]
PERF_ROLES = [User.Role.SALES, User.Role.COUNSELLING, User.Role.MANAGER, User.Role.DIGITAL_MARKETING]


def parse_money(value):
    if value is None:
        return 0.0
    s = re.sub(r"[^0-9.]", "", str(value))
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def visible_employees(user):
    qs = User.objects.filter(is_active=True, role__in=PERF_ROLES)
    if user.is_admin or user.is_md:
        return qs
    if user.is_manager:
        return qs.filter(Q(pk=user.pk) | Q(manager=user))
    return qs.filter(pk=user.pk)


def date_range(request):
    date_from = request.query_params.get("date_from")
    date_to = request.query_params.get("date_to")
    return date_from, date_to


def apply_lead_filters(qs, request, dates=True):
    slug = request.query_params.get("category_slug")
    dept = request.query_params.get("department")
    date_from, date_to = date_range(request)
    if slug:
        qs = qs.filter(category__slug=slug)
    if dept:
        qs = qs.filter(assigned_department_id=dept)
    if dates:
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
    return qs


def leads_for_employee(base_qs, emp):
    if emp.role == User.Role.DIGITAL_MARKETING:
        return base_qs.filter(created_by=emp)
    return base_qs.filter(assigned_to=emp)


def assigned_count_for(emp, request, current_qs):
    """Unique leads assigned to emp in the date range (assignment history), else current book."""
    date_from, date_to = date_range(request)
    slug = request.query_params.get("category_slug") or ""
    if emp.role == User.Role.DIGITAL_MARKETING:
        return current_qs.count()
    if not date_from and not date_to:
        return current_qs.count()
    return len(assigned_lead_ids(emp, date_from or "", date_to or "", slug))


def calls_for(emp, request):
    qs = LeadCall.objects.filter(employee=emp)
    slug = request.query_params.get("category_slug")
    date_from, date_to = date_range(request)
    if slug:
        qs = qs.filter(lead__category__slug=slug)
    if date_from:
        qs = qs.filter(called_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(called_at__date__lte=date_to)
    return qs


def followups_for(emp, request):
    qs = LeadFollowUp.objects.filter(assigned_to=emp)
    slug = request.query_params.get("category_slug")
    date_from, date_to = date_range(request)
    if slug:
        qs = qs.filter(lead__category__slug=slug)
    if date_from:
        qs = qs.filter(due_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(due_at__date__lte=date_to)
    return qs


def dept_name(emp):
    try:
        profile = emp.hr_profile
    except Exception:
        return ""
    if profile and profile.department_id:
        return profile.department.name
    return ""


def month_start(dt=None):
    d = dt or timezone.localdate()
    return d.replace(day=1)


def target_for(emp, month=None, category_id=None):
    m = month or month_start()
    qs = SalesTarget.objects.filter(employee=emp, month=m)
    if category_id:
        hit = qs.filter(category_id=category_id).first()
        if hit:
            return hit
    return qs.filter(category__isnull=True).first() or qs.first()


def build_row(emp, request, leads_qs):
    current_qs = apply_lead_filters(scoped_leads(request.user), request, dates=False)
    mine = leads_for_employee(current_qs, emp)
    kpi = build_employee_kpi(emp, request)
    leads = kpi["leads"]
    calls = kpi["calls"]
    fus = kpi["followups"]
    fin = kpi["finance"]
    tgt = kpi["targets"]
    ach = kpi["achievement"]
    by_category = kpi.get("by_category") or {}
    return {
        "employee_id_pk": emp.id,
        "name": emp.name,
        "employee_id": emp.employee_id or "",
        "role": emp.role,
        "department": dept_name(emp),
        "assigned": leads["assigned"],
        "current_assigned": leads["current_assigned"],
        "new": leads["new_assigned"],
        "contacted": leads["contacted"],
        "interested": leads["interested"],
        "negotiation": leads["negotiation"],
        "pending": leads["pending"],
        "hot": mine.filter(heat="hot").count(),
        "warm": mine.filter(heat="warm").count(),
        "cold": mine.filter(heat="cold").count(),
        "followups": fus["total_followups"],
        "completed_followups": fus["completed_followups"],
        "pending_followups": fus["pending_followups"],
        "overdue_followups": fus["overdue_followups"],
        "today_followups": fus["today_followups"],
        "missed_followups": fus["missed_followups"],
        "followup_completion_rate": fus["completion_rate"],
        "converted": leads["won"],
        "lost": leads["lost"],
        "total_calls": calls["total_calls"],
        "connected_calls": calls["connected_calls"],
        "call_daily": calls.get("daily") or [],
        "not_connected_calls": calls["not_connected_calls"],
        "busy_calls": calls["busy_calls"],
        "no_answer_calls": calls["no_answer_calls"],
        "interested_calls": calls["interested_calls"],
        "callback_calls": calls["callback_calls"],
        "call_duration_seconds": calls["call_duration_seconds"],
        "avg_duration_seconds": calls["avg_duration_seconds"],
        "conversion_rate": leads["conversion_rate"],
        "by_category": by_category,
        "expected_budget_total": fin["expected_budget_total"],
        "actual_revenue": fin["actual_revenue"],
        "collections": fin["collections"],
        "outstanding": fin["outstanding"],
        "revenue": fin["actual_revenue"],
        "revenue_is_actual": True,
        "revenue_label": fin["revenue_label"],
        "lead_target": tgt["lead_target"],
        "call_target": tgt["call_target"],
        "conversion_target": tgt["conversion_target"],
        "revenue_target": tgt["revenue_target"],
        "collection_target": tgt["collection_target"],
        "followup_target": tgt["followup_target"],
        "lead_achievement": ach["leads"],
        "call_achievement": ach["calls"],
        "followup_achievement": ach["followups"],
        "revenue_achievement": ach["revenue"],
        "collection_achievement": ach["collections"],
        "target_achievement": ach["combined"],
        "combined_formula": ach["combined_formula"],
        "kpi_weights": ach["weights"],
        "hot_lead_sla_hours": 24,
        "kpis": kpi,
    }


def score_row(row):
    """Configurable weighted score of KPI achievements. Missing targets are skipped, not treated as 100%."""
    if row.get("target_achievement") is not None:
        return row["target_achievement"]
    return None


class LeadCallSerializer(serializers.ModelSerializer):
    lead_number = serializers.CharField(source="lead.lead_number", read_only=True)
    company_name = serializers.CharField(source="lead.company_name", read_only=True)
    employee_name = serializers.CharField(source="employee.name", read_only=True)
    employee_code = serializers.CharField(source="employee.employee_id", read_only=True)
    duration_logged = serializers.SerializerMethodField()

    class Meta:
        model = LeadCall
        fields = (
            "id",
            "lead",
            "lead_number",
            "company_name",
            "employee",
            "employee_name",
            "employee_code",
            "called_at",
            "duration_seconds",
            "duration_logged",
            "call_type",
            "outcome",
            "notes",
            "next_follow_up",
            "source",
            "verified",
            "created_at",
        )
        read_only_fields = ("id", "source", "verified", "created_at", "employee")

    def get_duration_logged(self, obj):
        return obj.duration_seconds is not None


class SalesTargetSerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source="employee.name", read_only=True)
    employee_code = serializers.CharField(source="employee.employee_id", read_only=True)
    category_name = serializers.CharField(source="category.name", read_only=True)
    category_slug = serializers.CharField(source="category.slug", read_only=True)

    class Meta:
        model = SalesTarget
        fields = "__all__"
        extra_kwargs = {"category": {"required": False, "allow_null": True}}
        validators = []

    def validate(self, attrs):
        from calendar import monthrange

        month = attrs.get("month") or getattr(self.instance, "month", None)
        if month:
            month = month.replace(day=1)
            attrs["month"] = month
            attrs.setdefault("period_start", getattr(self.instance, "period_start", None) or month)
            last = month.replace(day=monthrange(month.year, month.month)[1])
            attrs.setdefault("period_end", getattr(self.instance, "period_end", None) or last)
            if not attrs.get("period_start"):
                attrs["period_start"] = month
            if not attrs.get("period_end"):
                attrs["period_end"] = last
        emp = attrs.get("employee") or getattr(self.instance, "employee", None)
        cat = attrs["category"] if "category" in attrs else getattr(self.instance, "category", None)
        qs = SalesTarget.objects.filter(employee=emp, month=month, category=cat)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("A target already exists for this employee, month and category. Edit the existing record instead.")
        return attrs


class LeadCallViewSet(viewsets.ModelViewSet):
    serializer_class = LeadCallSerializer
    permission_classes = [CanManageLeads]
    filterset_fields = ["outcome", "call_type", "employee", "lead"]
    search_fields = ["lead__lead_number", "lead__company_name", "notes"]

    def get_queryset(self):
        user = self.request.user
        qs = LeadCall.objects.select_related("lead", "employee", "lead__category")
        vis = visible_employees(user)
        qs = qs.filter(employee__in=vis, lead__in=scoped_leads(user))
        date_from, date_to = date_range(self.request)
        if date_from:
            qs = qs.filter(called_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(called_at__date__lte=date_to)
        emp = self.request.query_params.get("employee_id")
        if emp:
            qs = qs.filter(employee_id=emp)
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        lead = serializer.validated_data.get("lead")
        assert_lead_in_scope(user, lead)
        emp_id = self.request.data.get("employee")
        if emp_id and (user.is_admin or user.is_manager):
            emp = visible_employees(user).filter(pk=emp_id).first() or user
        else:
            emp = user
        call = serializer.save(employee=emp, source=LeadCall.Source.MANUAL, verified=False)
        lead = call.lead
        log_activity_row(
            lead,
            LeadActivity.Kind.CALL,
            f"{call.get_call_type_display()} · {call.get_outcome_display()}",
            body=call.notes,
            user=user,
        )
        if call.outcome in CONTACT_OUTCOMES and lead.status == Lead.Status.NEW:
            lead.status = Lead.Status.CONTACTED
            lead.save(update_fields=["status"])
        if call.next_follow_up:
            LeadFollowUp.objects.create(
                lead=lead, due_at=call.next_follow_up, notes=call.notes or "From call", assigned_to=emp, created_by=user
            )
            lead.next_follow_up = call.next_follow_up
            lead.save(update_fields=["next_follow_up"])
        if call.outcome == LeadCall.Outcome.CALLBACK and lead.assigned_to:
            notify(lead.assigned_to, "follow_up", f"Call back requested {lead.lead_number}", lead.company_name, link=f"/crm/leads/{lead.id}")


class SalesTargetViewSet(viewsets.ModelViewSet):
    serializer_class = SalesTargetSerializer
    permission_classes = [IsInternalUser]
    pagination_class = None

    def get_queryset(self):
        qs = SalesTarget.objects.select_related("employee", "category")
        vis = visible_employees(self.request.user)
        qs = qs.filter(employee__in=vis)
        month = self.request.query_params.get("month")
        if month:
            qs = qs.filter(month=month)
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        if not (user.is_admin or user.is_manager):
            raise PermissionDenied("Only admin or manager can set targets.")
        emp = serializer.validated_data.get("employee")
        if emp and emp not in visible_employees(user) and emp.pk != user.pk:
            if not visible_employees(user).filter(pk=emp.pk).exists():
                raise PermissionDenied("You cannot set targets for this employee.")
        month = serializer.validated_data.get("month")
        if month:
            serializer.validated_data["month"] = month.replace(day=1)
        try:
            serializer.save()
        except Exception as exc:
            if "unique" in str(exc).lower():
                raise ValidationError("A target already exists for this employee, month and category.")
            raise

    def perform_update(self, serializer):
        user = self.request.user
        if not (user.is_admin or user.is_manager):
            raise PermissionDenied("Only admin or manager can update targets.")
        serializer.save()

    def perform_destroy(self, instance):
        user = self.request.user
        if not (user.is_admin or user.is_manager):
            raise PermissionDenied("Only admin or manager can delete targets.")
        instance.delete()

    @action(detail=False, methods=["get", "put", "patch"])
    def kpi_weights(self, request):
        from company.models import CompanySettings

        settings_obj = CompanySettings.get_solo()
        if request.method == "GET":
            return Response(
                {
                    "leads": settings_obj.kpi_weight_leads,
                    "calls": settings_obj.kpi_weight_calls,
                    "followups": settings_obj.kpi_weight_followups,
                    "revenue": settings_obj.kpi_weight_revenue,
                    "formula": "Combined = (lead%×wL + call%×wC + follow-up%×wF + revenue%×wR) / sum(weights used). Zero-target KPIs are omitted, never treated as 100%.",
                }
            )
        if not (request.user.is_admin or request.user.is_manager):
            raise PermissionDenied("Only admin or manager can change KPI weights.")
        data = request.data or {}
        for key, field in (
            ("leads", "kpi_weight_leads"),
            ("calls", "kpi_weight_calls"),
            ("followups", "kpi_weight_followups"),
            ("revenue", "kpi_weight_revenue"),
        ):
            if key in data:
                val = int(data.get(key) or 0)
                if val < 0 or val > 100:
                    raise ValidationError({key: "Weight must be 0–100."})
                setattr(settings_obj, field, val)
        settings_obj.save()
        return Response(
            {
                "leads": settings_obj.kpi_weight_leads,
                "calls": settings_obj.kpi_weight_calls,
                "followups": settings_obj.kpi_weight_followups,
                "revenue": settings_obj.kpi_weight_revenue,
            }
        )


class SalesTeamViewSet(viewsets.ViewSet):
    permission_classes = [IsAuthenticated, IsInternalUser]
    pagination_class = None

    def list(self, request):
        return Response(
            [{"id": d.id, "name": d.name, "code": d.code} for d in Department.objects.filter(is_active=True)]
        )

    def _rows(self, request):
        leads_qs = apply_lead_filters(scoped_leads(request.user), request)
        q = (request.query_params.get("search") or "").strip().lower()
        rows = []
        for emp in visible_employees(request.user).select_related("hr_profile__department"):
            if q and q not in (emp.name or "").lower() and q not in (emp.employee_id or "").lower():
                continue
            row = build_row(emp, request, leads_qs)
            row["overall_score"] = score_row(row)
            rows.append(row)
        emp_filter = request.query_params.get("employee_id")
        if emp_filter:
            rows = [r for r in rows if str(r["employee_id_pk"]) == str(emp_filter)]
        return rows

    @action(detail=False, methods=["get"])
    def performance(self, request):
        rows = self._rows(request)
        ordering = request.query_params.get("ordering") or "-overall_score"
        reverse = ordering.startswith("-")
        key = ordering.lstrip("-")
        if key in {"assigned", "contacted", "hot", "converted", "lost", "total_calls", "connected_calls", "conversion_rate", "revenue", "actual_revenue", "collections", "target_achievement", "overall_score"}:
            rows.sort(key=lambda r: (r.get(key) is None, -(r.get(key) or 0) if reverse else (r.get(key) or 0)))
        if request.query_params.get("format") == "xlsx":
            headers = [
                "Employee",
                "ID",
                "Department",
                "Assigned",
                "Contacted",
                "Hot",
                "Warm",
                "Cold",
                "Calls",
                "Connected",
                "Follow-ups",
                "Converted",
                "Lost",
                "Conv %",
                "Actual Sales",
                "Collections",
                "Expected Budget",
                "Combined KPI",
                "Scooter",
                "Battery",
                "Cells",
                "Spare Parts",
                "Counselling",
            ]
            data = [
                (
                    r["name"],
                    r["employee_id"],
                    r["department"],
                    r["assigned"],
                    r["contacted"],
                    r["hot"],
                    r["warm"],
                    r["cold"],
                    r["total_calls"],
                    r["connected_calls"],
                    r["followups"],
                    r["converted"],
                    r["lost"],
                    r["conversion_rate"],
                    r["actual_revenue"],
                    r["collections"],
                    r["expected_budget_total"],
                    r["target_achievement"] if r["target_achievement"] is not None else "N/A",
                    r["by_category"].get("scooter", {}).get("assigned", 0),
                    r["by_category"].get("battery", {}).get("assigned", 0),
                    r["by_category"].get("cell", {}).get("assigned", 0),
                    r["by_category"].get("spare_parts", {}).get("assigned", 0),
                    r["by_category"].get("counselling", {}).get("assigned", 0),
                )
                for r in rows
            ]
            return _excel("sales-performance.xlsx", headers, data)
        date_from, date_to = date_range(request)
        unattr = unattributed_finance(date_from or "", date_to or "")
        scored = [r for r in rows if r.get("target_achievement") is not None]
        best = sorted(scored, key=lambda r: r["target_achievement"], reverse=True)[:5]
        below = [r for r in scored if r["target_achievement"] < 100]
        totals = {
            "employees": len(rows),
            "assigned": sum(r["assigned"] for r in rows),
            "interested": sum(r.get("interested") or 0 for r in rows),
            "hot": sum(r["hot"] for r in rows),
            "converted": sum(r["converted"] for r in rows),
            "lost": sum(r["lost"] for r in rows),
            "total_calls": sum(r["total_calls"] for r in rows),
            "connected_calls": sum(r["connected_calls"] for r in rows),
            "completed_followups": sum(r.get("completed_followups") or 0 for r in rows),
            "pending_followups": sum(r["pending_followups"] for r in rows),
            "overdue_followups": sum(r["overdue_followups"] for r in rows),
            "actual_revenue": round(sum(r.get("actual_revenue") or 0 for r in rows), 2),
            "collections": round(sum(r.get("collections") or 0 for r in rows), 2),
            "outstanding": round(sum(r.get("outstanding") or 0 for r in rows), 2),
            "unattributed_sales": unattr["actual_revenue"],
            "unattributed_invoices": unattr["invoice_count"],
            "expected_budget_total": round(sum(r["expected_budget_total"] for r in rows), 2),
            "revenue": round(sum(r.get("actual_revenue") or 0 for r in rows), 2),
            "revenue_label": "Actual Sales (excl. GST)",
            "revenue_notes": REVENUE_NOTES,
            "kpi_weights": kpi_weights(),
        }
        return Response(
            {
                "totals": totals,
                "results": rows,
                "best_performers": [{"id": r["employee_id_pk"], "name": r["name"], "achievement": r["target_achievement"]} for r in best],
                "below_target": [{"id": r["employee_id_pk"], "name": r["name"], "achievement": r["target_achievement"]} for r in below],
            }
        )

    @action(detail=False, methods=["get"])
    def leaderboard(self, request):
        rows = self._rows(request)
        def ranks(field):
            ordered = sorted(rows, key=lambda r: (r.get(field) is None, -(r.get(field) or 0)))
            return {r["employee_id_pk"]: i + 1 for i, r in enumerate(ordered)}

        r_calls = ranks("connected_calls")
        r_hot = ranks("hot")
        r_fu = ranks("followups")
        r_conv = ranks("converted")
        r_rate = ranks("conversion_rate")
        r_rev = ranks("revenue")
        r_tgt = ranks("target_achievement")
        r_score = ranks("overall_score")
        out = []
        for r in rows:
            pk = r["employee_id_pk"]
            out.append(
                {
                    **r,
                    "rank_overall": r_score[pk],
                    "rank_connected_calls": r_calls[pk],
                    "rank_hot": r_hot[pk],
                    "rank_followups": r_fu[pk],
                    "rank_converted": r_conv[pk],
                    "rank_conversion_rate": r_rate[pk],
                    "rank_revenue": r_rev[pk],
                    "rank_target": r_tgt[pk],
                }
            )
        out.sort(key=lambda x: x["rank_overall"])
        return Response(out)

    @action(detail=False, methods=["get"])
    def hot_leads(self, request):
        qs = apply_lead_filters(scoped_leads(request.user).filter(heat="hot"), request)
        emp = request.query_params.get("employee_id")
        if emp:
            if not visible_employees(request.user).filter(pk=emp).exists() and not (request.user.is_admin or request.user.is_md):
                raise PermissionDenied()
            qs = qs.filter(assigned_to_id=emp)
        today = timezone.localdate()
        sla = 24
        now = timezone.now()
        rows = []
        new = contacted = pending = converted = lost = no_fu = sla_breach = 0
        for lead in qs.select_related("assigned_to", "category")[:500]:
            last_call = lead.calls.order_by("-called_at").first()
            has_fu = bool(lead.next_follow_up)
            age_hours = (now - lead.created_at).total_seconds() / 3600 if lead.created_at else 0
            breach = lead.status == Lead.Status.NEW and age_hours > sla and not last_call
            if lead.status == Lead.Status.NEW:
                new += 1
            elif lead.status == Lead.Status.CONTACTED:
                contacted += 1
            elif lead.status == Lead.Status.WON:
                converted += 1
            elif lead.status == Lead.Status.LOST:
                lost += 1
            if lead.status in OPEN_STATUSES:
                pending += 1
            if not has_fu and lead.status in OPEN_STATUSES:
                no_fu += 1
            if breach:
                sla_breach += 1
            rows.append(
                {
                    "id": lead.id,
                    "lead_number": lead.lead_number,
                    "company_name": lead.company_name,
                    "mobile": lead.mobile,
                    "category_name": lead.category.name if lead.category else "",
                    "source": lead.source,
                    "assigned_to_name": lead.assigned_to.name if lead.assigned_to else "",
                    "assigned_to": lead.assigned_to_id,
                    "created_at": lead.created_at,
                    "last_contact_at": last_call.called_at if last_call else None,
                    "next_follow_up": lead.next_follow_up,
                    "heat": lead.heat,
                    "status": lead.status,
                    "sla_breach": breach,
                }
            )
        by_emp = list(qs.values("assigned_to__name").annotate(n=Count("id")).order_by("-n"))
        by_cat = list(qs.values("category__name").annotate(n=Count("id")).order_by("-n"))
        return Response(
            {
                "summary": {
                    "total": qs.count(),
                    "new": new,
                    "contacted": contacted,
                    "pending": pending,
                    "converted": converted,
                    "lost": lost,
                    "without_followup": no_fu,
                    "sla_breach": sla_breach,
                },
                "by_employee": by_emp,
                "by_category": by_cat,
                "results": rows,
            }
        )

    @action(detail=False, methods=["get"])
    def daily_calls(self, request):
        vis = visible_employees(request.user)
        emp_id = request.query_params.get("employee_id")
        day = request.query_params.get("date") or str(timezone.localdate())
        qs = LeadCall.objects.filter(employee__in=vis, called_at__date=day)
        if emp_id:
            qs = qs.filter(employee_id=emp_id)
        rows = []
        for emp in vis:
            mine = qs.filter(employee=emp)
            total = mine.count()
            if emp_id:
                try:
                    if emp.id != int(emp_id):
                        continue
                except (TypeError, ValueError):
                    continue
            if not total and emp_id is None:
                # still show team members with zero? include zeros for selected day
                pass
            connected = mine.filter(outcome__in=CONNECTED).count()
            duration = mine.exclude(duration_seconds=None).aggregate(s=Sum("duration_seconds"))["s"] or 0
            logged = mine.exclude(duration_seconds=None).count()
            rows.append(
                {
                    "employee_id_pk": emp.id,
                    "name": emp.name,
                    "employee_id": emp.employee_id or "",
                    "total_calls": total,
                    "connected_calls": connected,
                    "not_connected_calls": total - connected,
                    "call_duration_seconds": duration,
                    "avg_duration_seconds": round(duration / logged) if logged else None,
                    "interested": mine.filter(outcome=LeadCall.Outcome.INTERESTED).count(),
                    "callbacks": mine.filter(outcome=LeadCall.Outcome.CALLBACK).count(),
                    "followups_generated": mine.exclude(next_follow_up=None).count(),
                    "leads_converted": Lead.objects.filter(
                        assigned_to=emp, status=Lead.Status.WON, updated_at__date=day
                    ).count(),
                }
            )
        return Response({"date": day, "results": rows})

    @action(detail=False, methods=["get"])
    def employee_profile(self, request):
        pk = request.query_params.get("employee_id")
        emp = visible_employees(request.user).filter(pk=pk).first()
        if not emp:
            raise PermissionDenied("You cannot view this employee.")
        leads_qs = apply_lead_filters(scoped_leads(request.user), request)
        row = build_row(emp, request, leads_qs)
        row["overall_score"] = score_row(row)
        mine = leads_for_employee(leads_qs, emp)
        calls = list(
            LeadCallSerializer(calls_for(emp, request).select_related("lead", "employee")[:80], many=True).data
        )
        fus = list(
            followups_for(emp, request)
            .select_related("lead")
            .values("id", "lead_id", "due_at", "is_done", "outcome", "notes", "lead__lead_number", "lead__company_name")[:80]
        )
        daily = list(
            calls_for(emp, request)
            .annotate(day=TruncDate("called_at"))
            .values("day")
            .annotate(total=Count("id"), connected=Count("id", filter=Q(outcome__in=CONNECTED)))
            .order_by("day")
        )
        return Response(
            {
                "employee": {
                    "id": emp.id,
                    "name": emp.name,
                    "employee_id": emp.employee_id,
                    "email": emp.email,
                    "mobile": emp.mobile,
                    "role": emp.role,
                    "department": dept_name(emp),
                },
                "kpis": row,
                "leads": list(
                    mine.values(
                        "id",
                        "lead_number",
                        "company_name",
                        "mobile",
                        "status",
                        "heat",
                        "source",
                        "category__name",
                        "created_at",
                    )[:80]
                ),
                "calls": calls,
                "followups": fus,
                "daily_calls": daily,
            }
        )
