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
from accounts.permissions import IsInternalUser

from .crm_views import _excel, log_activity_row, scoped_leads
from .models import Department, Lead, LeadActivity, LeadCall, LeadFollowUp, SalesTarget
from .notify import notify

CONNECTED = {
    LeadCall.Outcome.CONNECTED,
    LeadCall.Outcome.INTERESTED,
    LeadCall.Outcome.NOT_INTERESTED,
    LeadCall.Outcome.CALLBACK,
}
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


def apply_lead_filters(qs, request):
    slug = request.query_params.get("category_slug")
    dept = request.query_params.get("department")
    date_from, date_to = date_range(request)
    if slug:
        qs = qs.filter(category__slug=slug)
    if dept:
        qs = qs.filter(assigned_department_id=dept)
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)
    return qs


def leads_for_employee(base_qs, emp):
    if emp.role == User.Role.DIGITAL_MARKETING:
        return base_qs.filter(created_by=emp)
    return base_qs.filter(assigned_to=emp)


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
    today = timezone.localdate()
    mine = leads_for_employee(leads_qs, emp)
    calls = calls_for(emp, request)
    fus = followups_for(emp, request)
    assigned = mine.count()
    converted = mine.filter(status=Lead.Status.WON).count()
    connected = calls.filter(outcome__in=CONNECTED).count()
    total_calls = calls.count()
    duration = calls.exclude(duration_seconds=None).aggregate(s=Sum("duration_seconds"))["s"] or 0
    revenue = sum(parse_money(v) for v in mine.filter(status=Lead.Status.WON).values_list("expected_budget", flat=True))
    tgt = target_for(emp)
    conv_tgt = (tgt.conversion_target if tgt else 0) or 0
    rev_tgt = float(tgt.revenue_target) if tgt else 0
    achievement = round((converted / conv_tgt) * 100, 1) if conv_tgt else (100.0 if converted else 0.0)
    return {
        "employee_id_pk": emp.id,
        "name": emp.name,
        "employee_id": emp.employee_id or "",
        "role": emp.role,
        "department": dept_name(emp),
        "assigned": assigned,
        "new": mine.filter(status=Lead.Status.NEW).count(),
        "contacted": mine.filter(status=Lead.Status.CONTACTED).count(),
        "interested": mine.filter(status=Lead.Status.INTERESTED).count(),
        "hot": mine.filter(heat="hot").count(),
        "warm": mine.filter(heat="warm").count(),
        "cold": mine.filter(heat="cold").count(),
        "followups": fus.count(),
        "pending_followups": fus.filter(is_done=False, due_at__date__gte=today).count(),
        "overdue_followups": fus.filter(is_done=False, due_at__date__lt=today).count(),
        "converted": converted,
        "lost": mine.filter(status=Lead.Status.LOST).count(),
        "total_calls": total_calls,
        "connected_calls": connected,
        "not_connected_calls": total_calls - connected,
        "call_duration_seconds": duration,
        "conversion_rate": round((converted / assigned) * 100, 1) if assigned else 0,
        "revenue": round(revenue, 2),
        "lead_target": tgt.lead_target if tgt else 0,
        "conversion_target": conv_tgt,
        "revenue_target": rev_tgt,
        "target_achievement": achievement,
        "hot_lead_sla_hours": tgt.hot_lead_sla_hours if tgt else 24,
    }


def score_row(row):
    return round(
        row["converted"] * 30
        + row["connected_calls"] * 0.4
        + row["hot"] * 8
        + (row["followups"] - row["overdue_followups"]) * 2
        + row["conversion_rate"] * 0.5
        + min(row["target_achievement"], 150) * 0.2,
        1,
    )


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

    class Meta:
        model = SalesTarget
        fields = "__all__"


class LeadCallViewSet(viewsets.ModelViewSet):
    serializer_class = LeadCallSerializer
    permission_classes = [IsInternalUser]
    filterset_fields = ["outcome", "call_type", "employee", "lead"]
    search_fields = ["lead__lead_number", "lead__company_name", "notes"]

    def get_queryset(self):
        user = self.request.user
        qs = LeadCall.objects.select_related("lead", "employee", "lead__category")
        vis = visible_employees(user)
        qs = qs.filter(employee__in=vis)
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
        if call.outcome in CONNECTED and lead.status == Lead.Status.NEW:
            lead.status = Lead.Status.CONTACTED
            lead.save(update_fields=["status"])
        if call.next_follow_up:
            LeadFollowUp.objects.create(
                lead=lead, due_at=call.next_follow_up, notes=call.notes or "From call", assigned_to=emp, created_by=user
            )
            lead.next_follow_up = call.next_follow_up
            lead.save(update_fields=["next_follow_up"])
        if call.outcome == LeadCall.Outcome.CALLBACK and lead.assigned_to:
            notify(lead.assigned_to, "followup", f"Call back requested {lead.lead_number}", lead.company_name, link=f"/crm/leads/{lead.id}")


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
        serializer.save()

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
        return rows

    @action(detail=False, methods=["get"])
    def performance(self, request):
        rows = self._rows(request)
        ordering = request.query_params.get("ordering") or "-overall_score"
        reverse = ordering.startswith("-")
        key = ordering.lstrip("-")
        if key in {"assigned", "contacted", "hot", "converted", "lost", "total_calls", "connected_calls", "conversion_rate", "revenue", "target_achievement", "overall_score"}:
            rows.sort(key=lambda r: r.get(key) or 0, reverse=reverse)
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
                "Revenue",
                "Target %",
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
                    r["revenue"],
                    r["target_achievement"],
                )
                for r in rows
            ]
            return _excel("sales-performance.xlsx", headers, data)
        totals = {
            "employees": len(rows),
            "assigned": sum(r["assigned"] for r in rows),
            "hot": sum(r["hot"] for r in rows),
            "converted": sum(r["converted"] for r in rows),
            "total_calls": sum(r["total_calls"] for r in rows),
            "connected_calls": sum(r["connected_calls"] for r in rows),
            "overdue_followups": sum(r["overdue_followups"] for r in rows),
            "revenue": round(sum(r["revenue"] for r in rows), 2),
        }
        return Response({"totals": totals, "results": rows})

    @action(detail=False, methods=["get"])
    def leaderboard(self, request):
        rows = self._rows(request)
        def ranks(field):
            ordered = sorted(rows, key=lambda r: r.get(field) or 0, reverse=True)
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
