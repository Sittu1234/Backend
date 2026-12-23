import csv
import io
import re
from datetime import timedelta

from django.db import connection, transaction
from django.db.models import Count, Q, OuterRef, Subquery
from django.db.models.functions import Coalesce, TruncDate
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from openpyxl import Workbook, load_workbook
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.models import User
from accounts.permissions import CanManageLeads, IsAdmin, IsInternalUser
from activity.utils import log_activity
from customers.models import Customer

from .crm_schema import COMMON_LEAD_FIELDS, missing_required_category_fields, seed_crm
from .models import (
    BusinessCategory,
    Campaign,
    CounsellingAdmission,
    Department,
    Lead,
    LeadActivity,
    LeadAssignment,
    LeadAssignmentRule,
    LeadConversion,
    LeadCustomField,
    LeadFollowUp,
    LeadImportBatch,
    LeadImportRow,
    LeadNote,
    LeadSource,
    LeadStatusHistory,
)
from .notify import notify
from .serializers import LeadFollowUpSerializer, LeadNoteSerializer, LeadSerializer
from .services import score_lead
from rest_framework import serializers


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CORE_KEYS = {f["key"] for f in COMMON_LEAD_FIELDS} | {
    "source",
    "campaign_name",
    "status",
    "assigned_to",
    "assigned_department",
    "category",
}


_COLUMN_CACHE = {}


def table_has_column(table, column):
    """True if the live DB has this column (avoids 500s before enterprise.0004 applies)."""
    key = f"{table}.{column}"
    if key in _COLUMN_CACHE:
        return _COLUMN_CACHE[key]
    try:
        with connection.cursor() as cursor:
            desc = connection.introspection.get_table_description(cursor, table)
        _COLUMN_CACHE[key] = column in {c.name for c in desc}
    except Exception:
        _COLUMN_CACHE[key] = False
    return _COLUMN_CACHE[key]


def digits(value):
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def valid_mobile(value):
    d = digits(value)
    return d[-10:] if len(d) >= 10 else ""


def log_activity_row(lead, kind, title, body="", user=None):
    LeadActivity.objects.create(lead=lead, kind=kind, title=title, body=body, created_by=user)


def record_assignment(
    lead,
    *,
    assigned_to,
    assigned_by=None,
    previous_user=None,
    department=None,
    remarks="",
    source=None,
):
    """Write LeadAssignment + assigned_at. No-op if assignee did not change."""
    new_id = getattr(assigned_to, "pk", assigned_to) if assigned_to else None
    prev_id = getattr(previous_user, "pk", previous_user) if previous_user else None
    if new_id == prev_id:
        return None
    last = LeadAssignment.objects.filter(lead=lead).order_by("-created_at", "-id").first()
    if last and last.assigned_to_id == new_id and last.previous_user_id == prev_id:
        return last
    now = timezone.now()
    lead.assigned_to_id = new_id
    if department is not None:
        lead.assigned_department = department
    fields = ["assigned_to", "updated_at"]
    if table_has_column("enterprise_lead", "assigned_at"):
        lead.assigned_at = now if new_id else None
        fields.append("assigned_at")
    if department is not None:
        fields.append("assigned_department")
    lead.save(update_fields=fields)
    payload = {
        "lead": lead,
        "previous_user_id": prev_id,
        "assigned_to_id": new_id,
        "department": department if department is not None else getattr(lead, "assigned_department", None),
        "remarks": (remarks or "")[:255],
        "assigned_by": assigned_by,
    }
    if table_has_column("enterprise_leadassignment", "source"):
        payload["source"] = source or LeadAssignment.Source.MANUAL
    return LeadAssignment.objects.create(**payload)


def apply_assignment_rules(lead, user=None):
    if lead.assigned_to_id:
        return False
    rules = LeadAssignmentRule.objects.filter(is_active=True).select_related("assigned_to", "department")
    for rule in rules:
        if rule.category_id and rule.category_id != lead.category_id:
            continue
        if rule.source and rule.source != lead.source:
            continue
        if rule.city and rule.city.lower() != (lead.city or "").lower():
            continue
        if not rule.assigned_to_id:
            continue
        record_assignment(
            lead,
            assigned_to=rule.assigned_to,
            assigned_by=user,
            previous_user=None,
            department=rule.department,
            remarks=f"Rule: {rule.name}",
            source=LeadAssignment.Source.AUTO_RULE,
        )
        return True
    return False


def scoped_leads(user):
    qs = Lead.objects.filter(is_deleted=False).select_related(
        "assigned_to",
        "created_by",
        "converted_dealer",
        "category",
        "campaign",
        "assigned_department",
        "import_batch",
    ).prefetch_related(
        "call_notes__author",
        "followups__assigned_to",
        "followups__created_by",
        "followups__lead",
    )
    if user.can_view_all_leads:
        return qs
    if user.is_digital_marketing:
        return qs.filter(created_by=user)
    if user.is_counselling:
        return qs.filter(Q(category__slug="counselling") & (Q(assigned_to=user) | Q(created_by=user)))
    if user.is_sales:
        return qs.filter(Q(assigned_to=user) | Q(created_by=user))
    return qs.none()


def can_assign_leads(user):
    return bool(user and user.is_authenticated and (user.is_admin or user.is_manager))


def assert_lead_in_scope(user, lead):
    if lead is None or not scoped_leads(user).filter(pk=getattr(lead, "pk", lead)).exists():
        raise PermissionDenied("You do not have access to this lead.")


def status_kpis(cqs):
    today = timezone.localdate()
    total = cqs.count()
    won = cqs.filter(status=Lead.Status.WON).count()
    followups = cqs.filter(
        next_follow_up__date__lte=today,
        status__in=["new", "contacted", "follow_up", "interested", "negotiation"],
    ).count()
    return {
        "total": total,
        "new": cqs.filter(status=Lead.Status.NEW).count(),
        "contacted": cqs.filter(status=Lead.Status.CONTACTED).count(),
        "interested": cqs.filter(status=Lead.Status.INTERESTED).count(),
        "followups": followups,
        "won": won,
        "converted": won,
        "lost": cqs.filter(status=Lead.Status.LOST).count(),
        "conversion_rate": round((won / total) * 100, 1) if total else 0,
    }


def category_schema(category):
    schema = list(category.field_schema or []) if category else []
    extras = []
    if category:
        for f in category.custom_fields.filter(is_active=True):
            extras.append(
                {
                    "key": f.key,
                    "label": f.label,
                    "type": f.field_type,
                    "options": f.options or [],
                    "required": f.is_required,
                    "custom": True,
                }
            )
    return schema + extras


class BusinessCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = BusinessCategory
        fields = "__all__"


class LeadCustomFieldSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeadCustomField
        fields = "__all__"


class LeadSourceSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeadSource
        fields = "__all__"


class CampaignSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source="category.name", read_only=True)
    marketing_employee_name = serializers.CharField(source="marketing_employee.name", read_only=True)
    stats = serializers.SerializerMethodField()

    class Meta:
        model = Campaign
        fields = "__all__"
        read_only_fields = ("id", "campaign_number", "created_at", "updated_at")

    def get_stats(self, obj):
        qs = obj.leads.filter(is_deleted=False)
        total = qs.count()
        converted = qs.filter(status=Lead.Status.WON).count()
        return {
            "total_leads": total,
            "contacted": qs.filter(status=Lead.Status.CONTACTED).count(),
            "interested": qs.filter(status=Lead.Status.INTERESTED).count(),
            "converted": converted,
            "lost": qs.filter(status=Lead.Status.LOST).count(),
            "conversion_pct": round((converted / total) * 100, 1) if total else 0,
        }


class LeadAssignmentSerializer(serializers.ModelSerializer):
    assigned_to_name = serializers.CharField(source="assigned_to.name", read_only=True)
    previous_user_name = serializers.CharField(source="previous_user.name", read_only=True)
    assigned_by_name = serializers.CharField(source="assigned_by.name", read_only=True)
    lead_number = serializers.CharField(source="lead.lead_number", read_only=True)

    class Meta:
        model = LeadAssignment
        fields = "__all__"
        read_only_fields = ("id", "assigned_by", "created_at", "updated_at")


class LeadActivitySerializer(serializers.ModelSerializer):
    created_by_name = serializers.CharField(source="created_by.name", read_only=True)

    class Meta:
        model = LeadActivity
        fields = "__all__"


class LeadImportBatchSerializer(serializers.ModelSerializer):
    uploaded_by_name = serializers.CharField(source="uploaded_by.name", read_only=True)
    category_name = serializers.CharField(source="category.name", read_only=True)

    class Meta:
        model = LeadImportBatch
        fields = "__all__"


class LeadImportRowSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeadImportRow
        fields = "__all__"


class LeadAssignmentRuleSerializer(serializers.ModelSerializer):
    assigned_to_name = serializers.CharField(source="assigned_to.name", read_only=True)
    category_name = serializers.CharField(source="category.name", read_only=True)
    department_name = serializers.CharField(source="department.name", read_only=True)

    class Meta:
        model = LeadAssignmentRule
        fields = "__all__"


class DepartmentTeamSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source="category.name", read_only=True)

    class Meta:
        model = Department
        fields = ("id", "name", "code", "description", "category", "category_name", "is_active")


def _excel(filename, headers, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(list(row))
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    res = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    res["Content-Disposition"] = f'attachment; filename="{filename}"'
    return res


class BusinessCategoryViewSet(viewsets.ModelViewSet):
    serializer_class = BusinessCategorySerializer
    permission_classes = [IsInternalUser]
    pagination_class = None
    search_fields = ["name", "slug"]
    filterset_fields = ["is_active"]

    def get_queryset(self):
        return BusinessCategory.objects.all()

    def get_permissions(self):
        if self.action in ("create", "update", "partial_update", "destroy"):
            return [IsAdmin()]
        return super().get_permissions()

    def list(self, request, *args, **kwargs):
        seed_crm()
        return super().list(request, *args, **kwargs)


class LeadSourceViewSet(viewsets.ModelViewSet):
    serializer_class = LeadSourceSerializer
    permission_classes = [IsInternalUser]
    pagination_class = None
    queryset = LeadSource.objects.all()

    def get_permissions(self):
        if self.request.method not in ("GET", "HEAD", "OPTIONS"):
            return [IsAdmin()]
        return super().get_permissions()

    def list(self, request, *args, **kwargs):
        seed_crm()
        return super().list(request, *args, **kwargs)


class LeadCustomFieldViewSet(viewsets.ModelViewSet):
    serializer_class = LeadCustomFieldSerializer
    permission_classes = [IsAdmin]
    queryset = LeadCustomField.objects.select_related("category")
    filterset_fields = ["category", "is_active"]
    pagination_class = None


class CampaignViewSet(viewsets.ModelViewSet):
    serializer_class = CampaignSerializer
    permission_classes = [CanManageLeads]
    search_fields = ["name", "campaign_number", "platform"]
    filterset_fields = ["category", "platform", "status", "marketing_employee"]

    def get_queryset(self):
        qs = Campaign.objects.select_related("category", "marketing_employee")
        user = self.request.user
        if user.is_digital_marketing:
            return qs.filter(marketing_employee=user)
        return qs


class LeadAssignmentRuleViewSet(viewsets.ModelViewSet):
    serializer_class = LeadAssignmentRuleSerializer
    permission_classes = [IsAdmin]
    queryset = LeadAssignmentRule.objects.select_related("category", "assigned_to", "department")
    pagination_class = None


class LeadViewSet(viewsets.ModelViewSet):
    serializer_class = LeadSerializer
    permission_classes = [CanManageLeads]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    search_fields = ["lead_number", "company_name", "contact_person", "mobile", "email", "city", "whatsapp"]
    filterset_fields = ["status", "source", "assigned_to", "state", "city", "category", "campaign", "heat", "created_by", "import_batch"]
    ordering_fields = ["created_at", "priority_score", "next_follow_up", "company_name"]

    def get_queryset(self):
        qs = scoped_leads(self.request.user)
        if not table_has_column("enterprise_lead", "assigned_at"):
            qs = qs.defer("assigned_at")
        slug = self.request.query_params.get("category_slug")
        if slug:
            qs = qs.filter(category__slug=slug)
        date_from = self.request.query_params.get("date_from")
        date_to = self.request.query_params.get("date_to")
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        unassigned = self.request.query_params.get("unassigned")
        if unassigned in ("1", "true"):
            qs = qs.filter(assigned_to__isnull=True)
        assigned = self.request.query_params.get("assigned")
        if assigned in ("1", "true"):
            qs = qs.filter(assigned_to__isnull=False)
        assigned_from = self.request.query_params.get("assigned_from")
        assigned_to_date = self.request.query_params.get("assigned_to_date")
        assignment_user = self.request.query_params.get("assignment_user")
        if assigned_from or assigned_to_date or assignment_user:
            hist = LeadAssignment.objects.filter(lead_id__in=qs.values("id"))
            if assigned_from:
                hist = hist.filter(created_at__date__gte=assigned_from)
            if assigned_to_date:
                hist = hist.filter(created_at__date__lte=assigned_to_date)
            if assignment_user:
                hist = hist.filter(assigned_to_id=assignment_user)
            match = Q(pk__in=hist.values("lead_id"))
            if table_has_column("enterprise_lead", "assigned_at") and (assigned_from or assigned_to_date):
                extra = Q()
                if assigned_from:
                    extra &= Q(assigned_at__date__gte=assigned_from)
                if assigned_to_date:
                    extra &= Q(assigned_at__date__lte=assigned_to_date)
                match |= extra
            qs = qs.filter(match)
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        extra = {"created_by": user}
        category = serializer.validated_data.get("category")
        data = serializer.validated_data.get("category_data") or {}
        if category:
            missing = missing_required_category_fields(category.slug, data)
            if missing:
                raise ValidationError({"category_data": f"Required: {', '.join(missing)}"})
        requested = serializer.validated_data.get("assigned_to")
        if not can_assign_leads(user):
            req_id = getattr(requested, "pk", requested)
            if requested and req_id != user.pk:
                raise PermissionDenied("Only admin or manager can assign leads.")
        if user.is_sales and not serializer.validated_data.get("assigned_to"):
            extra["assigned_to"] = user
        if user.is_digital_marketing:
            extra.setdefault("assigned_to", None)
        lead = serializer.save(**extra)
        if lead.assigned_to_id:
            src = LeadAssignment.Source.SELF if user.is_sales and lead.assigned_to_id == user.id else LeadAssignment.Source.MANUAL
            record_assignment(
                lead,
                assigned_to=lead.assigned_to,
                assigned_by=user,
                previous_user=None,
                source=src,
            )
        else:
            apply_assignment_rules(lead, user)
        lead.priority_score = score_lead(lead)
        lead.save(update_fields=["priority_score"])
        # Same mobile + same category is flagged in duplicate_check; create still allowed
        # so one customer can inquire in Scooter and Battery separately.
        log_activity(user, "create", "Lead", lead.id, f"Created {lead.lead_number}")
        log_activity_row(lead, LeadActivity.Kind.CREATED, "Lead created", user=user)
        if lead.assigned_to:
            notify(lead.assigned_to, "lead", f"New lead {lead.lead_number}", lead.company_name, link=f"/crm/leads/{lead.id}")
            log_activity_row(lead, LeadActivity.Kind.ASSIGNED, f"Assigned to {lead.assigned_to.name}", user=user)

    def perform_update(self, serializer):
        user = self.request.user
        previous = serializer.instance
        if user.is_digital_marketing and previous.created_by_id != user.id:
            raise PermissionDenied("You can only edit your own uploaded leads.")
        if previous.status == Lead.Status.WON and user.is_digital_marketing:
            raise PermissionDenied("Converted records cannot be modified.")
        old_status = previous.status
        old_assignee = previous.assigned_to_id
        if "assigned_to" in serializer.validated_data:
            new_assignee = serializer.validated_data.get("assigned_to")
            new_id = getattr(new_assignee, "pk", new_assignee)
            if new_id != old_assignee and not can_assign_leads(user):
                raise PermissionDenied("Only admin or manager can assign leads.")
        if "category_data" in serializer.validated_data or "category" in serializer.validated_data:
            cat = serializer.validated_data.get("category") or previous.category
            data = serializer.validated_data.get("category_data")
            if data is None:
                data = previous.category_data or {}
            if cat:
                missing = missing_required_category_fields(cat.slug, data)
                if missing:
                    raise ValidationError({"category_data": f"Required: {', '.join(missing)}"})
        new_status = serializer.validated_data.get("status", old_status)
        if new_status == Lead.Status.LOST and not (serializer.validated_data.get("lost_reason") or previous.lost_reason):
            raise ValidationError({"lost_reason": "Lost reason is required."})
        lead = serializer.save()
        if old_status != lead.status:
            LeadStatusHistory.objects.create(
                lead=lead, previous_status=old_status, new_status=lead.status, remarks=lead.lost_reason, changed_by=user
            )
            log_activity_row(lead, LeadActivity.Kind.STATUS, f"Status {old_status} → {lead.status}", user=user)
        if old_assignee != lead.assigned_to_id:
            record_assignment(
                lead,
                assigned_to=lead.assigned_to,
                assigned_by=user,
                previous_user=old_assignee,
                source=LeadAssignment.Source.MANUAL,
            )
            if lead.assigned_to:
                notify(lead.assigned_to, "assign", f"Lead reassigned {lead.lead_number}", lead.company_name, link=f"/crm/leads/{lead.id}")
            log_activity_row(lead, LeadActivity.Kind.ASSIGNED, "Lead assigned", user=user)
        lead.priority_score = score_lead(lead)
        lead.save(update_fields=["priority_score"])
        log_activity(user, "update", "Lead", lead.id, f"Updated {lead.lead_number}")

    def destroy(self, request, *args, **kwargs):
        if not request.user.is_admin:
            raise PermissionDenied("Only admin can delete leads.")
        lead = self.get_object()
        if lead.status == Lead.Status.WON:
            raise ValidationError("Converted leads cannot be deleted.")
        lead.is_deleted = True
        lead.save(update_fields=["is_deleted"])
        return Response({"detail": "Lead removed."})

    @action(detail=True, methods=["post"])
    def notes(self, request, pk=None):
        lead = self.get_object()
        ser = LeadNoteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ser.save(lead=lead, author=request.user)
        log_activity_row(lead, LeadActivity.Kind.NOTE, "Remark added", ser.validated_data.get("body", ""), request.user)
        return Response(LeadSerializer(lead).data)

    @action(detail=True, methods=["post"])
    def followups(self, request, pk=None):
        lead = self.get_object()
        ser = LeadFollowUpSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        fu = ser.save(lead=lead, created_by=request.user, assigned_to=ser.validated_data.get("assigned_to") or lead.assigned_to)
        lead.next_follow_up = fu.due_at
        if lead.status == Lead.Status.NEW:
            lead.status = Lead.Status.FOLLOW_UP
        lead.priority_score = score_lead(lead)
        lead.save(update_fields=["next_follow_up", "status", "priority_score"])
        log_activity_row(lead, LeadActivity.Kind.FOLLOWUP, f"Follow-up {fu.due_at}", user=request.user)
        if lead.assigned_to:
            notify(lead.assigned_to, "follow_up", f"Follow-up {lead.lead_number}", str(fu.due_at), link="/crm/followups")
        return Response(LeadSerializer(lead).data)

    @action(detail=True, methods=["get"])
    def timeline(self, request, pk=None):
        lead = self.get_object()
        history = LeadStatusHistory.objects.filter(lead=lead).select_related("changed_by")
        return Response(
            {
                "activities": LeadActivitySerializer(lead.activities.select_related("created_by"), many=True).data,
                "status_history": [
                    {
                        "id": h.id,
                        "previous_status": h.previous_status,
                        "new_status": h.new_status,
                        "remarks": h.remarks,
                        "changed_by_name": h.changed_by.name if h.changed_by else "",
                        "created_at": h.created_at,
                    }
                    for h in history
                ],
            }
        )

    @action(detail=True, methods=["get"])
    def next_in_queue(self, request, pk=None):
        lead = self.get_object()
        qs = self.get_queryset().exclude(status__in=[Lead.Status.WON, Lead.Status.LOST]).exclude(pk=lead.pk).order_by("id")
        nxt = qs.filter(id__gt=lead.id).first() or qs.first()
        if not nxt:
            return Response({"id": None, "detail": "No more open leads"})
        return Response(
            {
                "id": nxt.id,
                "lead_number": nxt.lead_number,
                "company_name": nxt.company_name,
                "status": nxt.status,
            }
        )

    @action(detail=True, methods=["get"])
    def previous_in_queue(self, request, pk=None):
        lead = self.get_object()
        qs = self.get_queryset().exclude(status__in=[Lead.Status.WON, Lead.Status.LOST]).exclude(pk=lead.pk)
        prev = qs.filter(id__lt=lead.id).order_by("-id").first() or qs.order_by("-id").first()
        if not prev:
            return Response({"id": None, "detail": "No earlier open lead"})
        return Response(
            {
                "id": prev.id,
                "lead_number": prev.lead_number,
                "company_name": prev.company_name,
                "status": prev.status,
            }
        )

    @action(detail=True, methods=["get"])
    def related(self, request, pk=None):
        lead = self.get_object()
        qs = scoped_leads(request.user).filter(mobile=lead.mobile).exclude(pk=lead.pk)
        return Response(
            [
                {
                    "id": l.id,
                    "lead_number": l.lead_number,
                    "company_name": l.company_name,
                    "category_name": l.category.name if l.category else "",
                    "status": l.status,
                    "source": l.source,
                    "assigned_to_name": l.assigned_to.name if l.assigned_to else "",
                    "created_at": l.created_at,
                }
                for l in qs[:25]
            ]
        )

    @action(detail=True, methods=["post"])
    def convert_dealer(self, request, pk=None):
        lead = self.get_object()
        if lead.converted_dealer_id:
            raise ValidationError("Lead already converted.")
        existing = Customer.objects.filter(party_type=Customer.PartyType.DEALER, mobile=lead.mobile).first()
        if existing:
            raise ValidationError(f"Dealer already exists for this mobile (#{existing.id}).")
        dealer = Customer.objects.create(
            customer_name=lead.contact_person,
            company_name=lead.company_name,
            party_type=Customer.PartyType.DEALER,
            mobile=lead.mobile,
            alternate_number=lead.alternate_mobile,
            email=lead.email,
            state=lead.state or "Uttar Pradesh",
            city=lead.city or "-",
            pincode=lead.pincode or request.data.get("pincode") or "000000",
            billing_address=lead.address or request.data.get("billing_address") or f"{lead.city}, {lead.state}",
            contact_person=lead.contact_person,
            assigned_to=lead.assigned_to,
            created_by=request.user,
            notes=f"Converted from {lead.lead_number}",
        )
        lead.converted_dealer = dealer
        lead.status = Lead.Status.WON
        lead.priority_score = score_lead(lead)
        lead.save(update_fields=["converted_dealer", "status", "priority_score"])
        LeadConversion.objects.create(lead=lead, kind=LeadConversion.Kind.DEALER, dealer=dealer, converted_by=request.user)
        log_activity_row(lead, LeadActivity.Kind.CONVERTED, f"Converted to dealer #{dealer.id}", user=request.user)
        notify(lead.assigned_to or request.user, "convert", f"Lead converted {lead.lead_number}", dealer.company_name, link=f"/dealers/{dealer.id}")
        log_activity(request.user, "convert", "Lead", lead.id, f"{lead.lead_number} → dealer {dealer.id}")
        return Response({"lead": LeadSerializer(lead).data, "dealer_id": dealer.id})

    @action(detail=True, methods=["post"])
    def convert_counselling(self, request, pk=None):
        lead = self.get_object()
        if hasattr(lead, "admission"):
            raise ValidationError("Counselling lead already converted.")
        data = lead.category_data or {}
        student_name = data.get("student_name") or lead.contact_person
        mobile = valid_mobile(data.get("student_mobile") or lead.mobile)
        dup = CounsellingAdmission.objects.filter(student_mobile=mobile).exclude(student_mobile="").first()
        if dup:
            raise ValidationError(f"Student already exists from {dup.lead.lead_number}.")
        admission = CounsellingAdmission.objects.create(
            lead=lead,
            student_name=student_name,
            parent_name=data.get("parent_name") or "",
            student_mobile=mobile,
            parent_mobile=valid_mobile(data.get("parent_mobile")),
            email=data.get("student_email") or lead.email,
            course=data.get("interested_course") or lead.product_interest,
            institute=data.get("education_institute") or "",
            session=data.get("academic_session") or "",
            city=data.get("student_city") or lead.city,
            state=data.get("student_state") or lead.state,
            created_by=request.user,
        )
        lead.status = Lead.Status.WON
        lead.save(update_fields=["status"])
        LeadConversion.objects.create(
            lead=lead,
            kind=LeadConversion.Kind.COUNSELLING,
            student_name=student_name,
            course=admission.course,
            institute=admission.institute,
            converted_by=request.user,
        )
        log_activity_row(lead, LeadActivity.Kind.CONVERTED, "Converted to counselling admission", user=request.user)
        return Response({"lead": LeadSerializer(lead).data, "admission_id": admission.id})

    @action(detail=False, methods=["get"])
    def pipeline(self, request):
        qs = self.filter_queryset(self.get_queryset())
        data = [{"status": v, "label": l, "count": qs.filter(status=v).count()} for v, l in Lead.Status.choices]
        due = qs.filter(
            next_follow_up__date__lte=timezone.localdate(),
            status__in=["new", "contacted", "follow_up", "interested", "negotiation"],
        )
        return Response({"pipeline": data, "followups_due": due.count(), "hot": qs.filter(heat="hot").count()})

    @action(detail=False, methods=["get"])
    def added_summary(self, request):
        qs = self.filter_queryset(self.get_queryset())
        by = (request.query_params.get("by") or "").lower()
        date_field = "created_at"
        if by == "assigned":
            assignee = request.query_params.get("assigned_to")
            if assignee:
                qs = qs.filter(assigned_to_id=assignee)
            elif getattr(request.user, "is_sales", False) or getattr(request.user, "is_counselling", False):
                qs = qs.filter(assigned_to=request.user)
            else:
                qs = qs.filter(assigned_to__isnull=False)
            last_asg = LeadAssignment.objects.filter(
                lead_id=OuterRef("pk"),
                assigned_to_id=OuterRef("assigned_to_id"),
            ).order_by("-created_at", "-id")
            assign_dt = Subquery(last_asg.values("created_at")[:1])
            if table_has_column("enterprise_lead", "assigned_at"):
                qs = qs.annotate(bucket=TruncDate(Coalesce("assigned_at", assign_dt, "created_at")))
            else:
                qs = qs.annotate(bucket=TruncDate(Coalesce(assign_dt, "created_at")))
            dates = [d for d in qs.values_list("bucket", flat=True).distinct().order_by("-bucket") if d][:40]
            date_field = "bucket"
        else:
            dates = list(reversed(list(qs.dates("created_at", "day"))[-40:]))

        by_date = []
        for day in dates:
            day_qs = qs.filter(bucket=day) if date_field == "bucket" else qs.filter(created_at__date=day)
            cats = list(day_qs.values("category__name").annotate(n=Count("id")).order_by("-n"))
            sources = list(day_qs.values("source").annotate(n=Count("id")).order_by("-n"))
            people = list(day_qs.values("created_by__name").annotate(n=Count("id")).order_by("-n"))
            related = []
            related += [f"{c['category__name'] or 'No category'} ({c['n']})" for c in cats]
            related += [f"{s['source'] or 'other'} ({s['n']})" for s in sources]
            by_date.append(
                {
                    "date": str(day),
                    "count": day_qs.count(),
                    "related": " · ".join(related),
                    "categories": cats,
                    "sources": sources,
                    "uploaded_by": people,
                }
            )
        return Response(
            {
                "total": qs.count(),
                "by_date": by_date,
                "by_category": list(qs.values("category__name").annotate(n=Count("id")).order_by("-n")),
                "by_source": list(qs.values("source").annotate(n=Count("id")).order_by("-n")),
            }
        )

    @action(detail=False, methods=["get"])
    def dashboard(self, request):
        qs = self.filter_queryset(self.get_queryset())
        today = timezone.localdate()
        week = today - timedelta(days=7)
        month = today.replace(day=1)

        by_category = list(qs.values("category__name", "category__slug").annotate(count=Count("id")).order_by("-count"))
        by_source = list(qs.values("source").annotate(count=Count("id")).order_by("-count"))
        by_campaign = list(
            qs.exclude(campaign_name="").values("campaign_name").annotate(count=Count("id")).order_by("-count")[:12]
        )
        sales_perf = list(
            qs.exclude(assigned_to=None)
            .values("assigned_to__id", "assigned_to__name")
            .annotate(total=Count("id"), converted=Count("id", filter=Q(status=Lead.Status.WON)))
            .order_by("-total")[:12]
        )
        mkt_perf = list(
            qs.filter(created_by__role=User.Role.DIGITAL_MARKETING)
            .values("created_by__id", "created_by__name")
            .annotate(total=Count("id"), converted=Count("id", filter=Q(status=Lead.Status.WON)))
            .order_by("-total")[:12]
        )
        daily = []
        for i in range(13, -1, -1):
            d = today - timedelta(days=i)
            daily.append({"date": str(d), "count": qs.filter(created_at__date=d).count()})
        monthly = []
        y, m = today.year, today.month
        for i in range(11, -1, -1):
            mm = m - i
            yy = y
            while mm <= 0:
                mm += 12
                yy -= 1
            monthly.append(
                {
                    "month": f"{yy}-{mm:02d}",
                    "count": qs.filter(created_at__year=yy, created_at__month=mm).count(),
                }
            )
        overall = status_kpis(qs)
        category_kpis = []
        for cat in BusinessCategory.objects.filter(is_active=True).order_by("sort_order", "id"):
            row = status_kpis(qs.filter(category=cat))
            row["slug"] = cat.slug
            row["name"] = cat.name
            category_kpis.append(row)
        source_kpis = []
        for row in by_source:
            src = row["source"]
            sk = status_kpis(qs.filter(source=src))
            sk["source"] = src
            source_kpis.append(sk)
        return Response(
            {
                "total": overall["total"],
                "new": overall["new"],
                "contacted": overall["contacted"],
                "interested": overall["interested"],
                "hot": qs.filter(heat="hot").count(),
                "followups_due": overall["followups"],
                "followups": overall["followups"],
                "followups_overdue": qs.filter(
                    next_follow_up__date__lt=today,
                    status__in=["new", "contacted", "follow_up", "interested", "negotiation"],
                ).count(),
                "converted": overall["converted"],
                "won": overall["won"],
                "lost": overall["lost"],
                "today": qs.filter(created_at__date=today).count(),
                "week": qs.filter(created_at__date__gte=week).count(),
                "month": qs.filter(created_at__date__gte=month).count(),
                "conversion_rate": overall["conversion_rate"],
                "by_category": by_category,
                "category_kpis": category_kpis,
                "by_source": by_source,
                "source_kpis": source_kpis,
                "by_campaign": by_campaign,
                "sales_performance": sales_perf,
                "marketing_performance": mkt_perf,
                "daily": daily,
                "monthly": monthly,
                "funnel": [{"status": v, "label": l, "name": l, "count": qs.filter(status=v).count()} for v, l in Lead.Status.choices],
            }
        )

    @action(detail=False, methods=["get"])
    def duplicate_check(self, request):
        mobile = valid_mobile(request.query_params.get("mobile"))
        email = (request.query_params.get("email") or "").strip().lower()
        exclude = request.query_params.get("exclude")
        qs = scoped_leads(request.user)
        if exclude:
            qs = qs.exclude(pk=exclude)
        matches = Lead.objects.none()
        if mobile:
            matches = qs.filter(Q(mobile=mobile) | Q(whatsapp=mobile) | Q(alternate_mobile=mobile))
        if email:
            matches = matches | qs.filter(email__iexact=email) if mobile else qs.filter(email__iexact=email)
        rows = list(matches.distinct()[:8])
        return Response(
            {
                "count": len(rows),
                "duplicates": [
                    {
                        "id": l.id,
                        "lead_number": l.lead_number,
                        "company_name": l.company_name,
                        "mobile": l.mobile,
                        "email": l.email,
                        "city": l.city,
                        "category_name": l.category.name if l.category else "",
                        "category_slug": l.category.slug if l.category else "",
                        "status": l.status,
                        "assigned_to_name": l.assigned_to.name if l.assigned_to else "",
                    }
                    for l in rows
                ],
            }
        )

    @action(detail=False, methods=["post"])
    def bulk_status(self, request):
        if not (request.user.is_admin or request.user.is_manager):
            raise PermissionDenied("Only admin or manager can bulk-update status.")
        ids = request.data.get("lead_ids") or []
        new_status = request.data.get("status")
        valid = {v for v, _ in Lead.Status.choices}
        if new_status not in valid:
            raise ValidationError("Invalid status.")
        if new_status == Lead.Status.LOST and not request.data.get("lost_reason"):
            raise ValidationError("Lost reason is required.")
        qs = self.get_queryset().filter(id__in=ids).exclude(status=Lead.Status.WON)
        count = 0
        for lead in qs:
            old = lead.status
            if old == new_status:
                continue
            lead.status = new_status
            if new_status == Lead.Status.LOST:
                lead.lost_reason = request.data.get("lost_reason") or lead.lost_reason
            lead.save(update_fields=["status", "lost_reason"] if new_status == Lead.Status.LOST else ["status"])
            LeadStatusHistory.objects.create(
                lead=lead, previous_status=old, new_status=new_status, remarks="Bulk status update", changed_by=request.user
            )
            log_activity_row(lead, LeadActivity.Kind.STATUS, f"Status {old} → {new_status}", user=request.user)
            count += 1
        return Response({"updated": count})

    @action(detail=False, methods=["get"])
    def export(self, request):
        qs = self.filter_queryset(self.get_queryset())
        return _excel(
            "leads.xlsx",
            ["Lead", "Category", "Company", "Contact", "Mobile", "Source", "Campaign", "Status", "Priority", "Assigned", "Created"],
            [
                (
                    l.lead_number,
                    l.category.name if l.category else "",
                    l.company_name,
                    l.contact_person,
                    l.mobile,
                    l.source,
                    l.campaign_name,
                    l.status,
                    l.heat,
                    l.assigned_to.name if l.assigned_to else "",
                    l.created_at.strftime("%Y-%m-%d %H:%M") if l.created_at else "",
                )
                for l in qs[:5000]
            ],
        )

    @action(detail=False, methods=["get"])
    def schema(self, request):
        seed_crm()
        slug = request.query_params.get("category")
        cat = BusinessCategory.objects.filter(slug=slug).first() if slug else None
        return Response(
            {
                "common": COMMON_LEAD_FIELDS,
                "category": BusinessCategorySerializer(cat).data if cat else None,
                "fields": category_schema(cat) if cat else [],
                "sources": LeadSourceSerializer(LeadSource.objects.filter(is_active=True), many=True).data,
                "statuses": [{"value": v, "label": l} for v, l in Lead.Status.choices],
                "heats": [{"value": v, "label": l} for v, l in Lead.Heat.choices],
            }
        )

    @action(detail=False, methods=["get"])
    def import_template(self, request):
        seed_crm()
        slug = (request.query_params.get("category") or "").strip()
        if not slug:
            raise ValidationError("Select a product category to download the template.")
        cat = BusinessCategory.objects.filter(slug=slug).first()
        if not cat:
            raise ValidationError("Unknown product category.")
        headers = [f["label"] for f in COMMON_LEAD_FIELDS]
        if cat:
            headers += [f["label"] for f in category_schema(cat)]
        wb = Workbook()
        ws = wb.active
        ws.title = "Leads"
        ws.append(headers)
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        res = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        res["Content-Disposition"] = f'attachment; filename="{slug}-leads-template.xlsx"'
        return res

    @action(detail=False, methods=["post"])
    def sync_sheet(self, request):
        if not (request.user.is_admin or request.user.is_manager):
            raise PermissionDenied("Only admin or manager can sync the Google Sheet.")
        from .google_sheet import SheetError, sync_sheet

        try:
            stats = sync_sheet(actor=request.user)
        except SheetError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        return Response(stats)

    @action(detail=False, methods=["post"])
    def bulk(self, request):
        user = request.user
        if not (
            user.is_admin
            or user.is_digital_marketing
            or user.is_manager
            or user.is_sales
            or user.is_counselling
        ):
            raise PermissionDenied("You cannot add leads.")
        seed_crm()
        category = BusinessCategory.objects.filter(pk=request.data.get("category")).first()
        source = request.data.get("source") or "direct"
        campaign = Campaign.objects.filter(pk=request.data.get("campaign")).first() if request.data.get("campaign") else None
        campaign_name = request.data.get("campaign_name") or (campaign.name if campaign else "")
        assigned = User.objects.filter(pk=request.data.get("assigned_to")).first() if request.data.get("assigned_to") else None
        rows = request.data.get("leads") or []
        created, failed = [], []
        for i, raw in enumerate(rows, start=1):
            payload = raw if isinstance(raw, dict) else {}
            mobile = valid_mobile(payload.get("mobile"))
            name = (payload.get("company_name") or payload.get("contact_person") or "").strip()
            if not name and not mobile:
                continue
            if not mobile:
                failed.append({"row": i, "error": "Mobile number required", "payload": payload})
                continue
            if not name:
                failed.append({"row": i, "error": "Name required", "payload": payload})
                continue
            existing = Lead.objects.filter(mobile=mobile, is_deleted=False)
            if category:
                existing = existing.filter(category=category)
            existing = existing.first()
            if existing:
                failed.append(
                    {
                        "row": i,
                        "error": f"Duplicate mobile — already {existing.lead_number} ({existing.category.name if existing.category else 'no category'})",
                        "payload": payload,
                    }
                )
                continue
            contact = (payload.get("contact_person") or name).strip()
            lead = Lead(
                company_name=name,
                contact_person=contact,
                mobile=mobile,
                whatsapp=valid_mobile(payload.get("whatsapp")) or mobile,
                email=(payload.get("email") or "").strip(),
                city=(payload.get("city") or "").strip(),
                state=(payload.get("state") or "").strip(),
                pincode=(payload.get("pincode") or "").strip(),
                address=(payload.get("address") or "").strip(),
                product_interest=(payload.get("product_interest") or "").strip(),
                notes=(payload.get("notes") or "").strip(),
                source=source,
                category=category,
                campaign=campaign,
                campaign_name=campaign_name,
                assigned_to=assigned,
                created_by=user,
            )
            lead.priority_score = score_lead(lead)
            lead.save()
            if assigned:
                record_assignment(
                    lead,
                    assigned_to=assigned,
                    assigned_by=user,
                    previous_user=None,
                    source=LeadAssignment.Source.IMPORT,
                )
            else:
                apply_assignment_rules(lead, user)
            log_activity_row(lead, LeadActivity.Kind.CREATED, "Lead created from bulk table", user=user)
            created.append({"row": i, "id": lead.id, "lead_number": lead.lead_number})
        return Response({"created": len(created), "failed": failed, "leads": created})

    @action(detail=False, methods=["post"])
    def import_preview(self, request):
        return self._import(request, confirm=False)

    @action(detail=False, methods=["post"])
    def import_confirm(self, request):
        return self._import(request, confirm=True)

    def _import(self, request, confirm):
        user = request.user
        if not (user.is_admin or user.is_digital_marketing or user.is_manager):
            raise PermissionDenied("You cannot import leads.")
        seed_crm()
        if confirm and request.data.get("batch_id"):
            return self._confirm_batch(request)

        upload = request.FILES.get("file")
        if not upload:
            raise ValidationError("Upload an Excel or CSV file.")
        name = upload.name.lower()
        if not (name.endswith(".xlsx") or name.endswith(".csv")):
            raise ValidationError("Only .xlsx and .csv files are supported.")
        category_id = request.data.get("category")
        source = request.data.get("source") or "other"
        campaign_id = request.data.get("campaign") or None
        campaign_name = request.data.get("campaign_name") or ""
        mapping = request.data.get("column_map")
        if isinstance(mapping, str):
            import json

            mapping = json.loads(mapping or "{}")
        mapping = mapping or {}
        category = BusinessCategory.objects.filter(pk=category_id).first() if category_id else None
        if not category:
            raise ValidationError("Select a product category. Imports are not defaulted to Scooter.")
        campaign = Campaign.objects.filter(pk=campaign_id).first() if campaign_id else None
        if campaign and not campaign_name:
            campaign_name = campaign.name

        rows_raw, headers = _read_tabular(upload, name)
        schema = category_schema(category) if category else []
        field_by_label = {f["label"].strip().lower(): f["key"] for f in COMMON_LEAD_FIELDS}
        field_by_label.update({f["label"].strip().lower(): f["key"] for f in schema})
        field_by_key = {f["key"]: f["key"] for f in COMMON_LEAD_FIELDS}
        field_by_key.update({f["key"]: f["key"] for f in schema})

        def map_col(header):
            h = str(header or "").strip()
            if h in mapping:
                return mapping[h]
            low = h.lower()
            return field_by_label.get(low) or field_by_key.get(low.replace(" ", "_"))

        batch = LeadImportBatch.objects.create(
            category=category,
            source=source,
            campaign=campaign,
            campaign_name=campaign_name,
            uploaded_by=user,
            file_name=upload.name,
            column_map=mapping,
            status=LeadImportBatch.Status.PREVIEW,
            total_rows=len(rows_raw),
        )
        preview = []
        for idx, raw in enumerate(rows_raw, start=2):
            payload = {}
            for header, value in zip(headers, raw):
                key = map_col(header)
                if key:
                    payload[key] = "" if value is None else str(value).strip()
            status, error = _validate_import_row(payload, category)
            mobile = valid_mobile(payload.get("mobile"))
            existing = None
            if mobile:
                existing_qs = Lead.objects.filter(mobile=mobile, is_deleted=False, category=category)
                existing = existing_qs.first()
                if existing and status == "valid":
                    status, error = "duplicate", f"Mobile already exists on {existing.lead_number} for {category.name}"
            row = LeadImportRow.objects.create(
                batch=batch,
                row_number=idx,
                status=status,
                error=error,
                payload=payload,
                lead=existing,
            )
            preview.append(LeadImportRowSerializer(row).data)
        batch.success_count = batch.rows.filter(status="valid").count()
        batch.duplicate_count = batch.rows.filter(status="duplicate").count()
        batch.failed_count = batch.rows.filter(status="failed").count()
        batch.save()
        return Response({"batch": LeadImportBatchSerializer(batch).data, "rows": preview[:3000], "headers": headers})

    def _confirm_batch(self, request):
        user = request.user
        batch = LeadImportBatch.objects.filter(pk=request.data.get("batch_id")).first()
        if not batch:
            raise ValidationError("Import batch not found.")
        if batch.uploaded_by_id != user.id and not user.is_admin:
            raise PermissionDenied("You cannot confirm this import.")
        mode = request.data.get("duplicate_mode") or LeadImportBatch.DuplicateMode.SKIP
        if mode in (LeadImportBatch.DuplicateMode.UPDATE, LeadImportBatch.DuplicateMode.CREATE_NEW) and not user.is_admin:
            raise PermissionDenied("Only admin can update or import duplicates as new.")
        assign_to = request.data.get("assigned_to")
        assignee = User.objects.filter(pk=assign_to).first() if assign_to else None
        batch.duplicate_mode = mode
        batch.status = LeadImportBatch.Status.PROCESSING
        batch.save(update_fields=["duplicate_mode", "status"])
        success = dup = failed = 0
        try:
            with transaction.atomic():
                for row in batch.rows.select_related("lead"):
                    payload = row.payload or {}
                    if row.status == "failed":
                        failed += 1
                        continue
                    if row.status == "duplicate":
                        if mode == LeadImportBatch.DuplicateMode.SKIP:
                            row.status = LeadImportRow.Status.SKIPPED
                            row.save(update_fields=["status"])
                            dup += 1
                            continue
                        if mode == LeadImportBatch.DuplicateMode.UPDATE and row.lead:
                            _apply_payload(row.lead, payload, batch)
                            row.lead.save()
                            if assignee:
                                record_assignment(
                                    row.lead,
                                    assigned_to=assignee,
                                    assigned_by=user,
                                    previous_user=row.lead.assigned_to,
                                    source=LeadAssignment.Source.IMPORT,
                                )
                            row.status = LeadImportRow.Status.UPDATED
                            row.save(update_fields=["status"])
                            dup += 1
                            continue
                    lead = Lead(
                        created_by=user,
                        category=batch.category,
                        source=batch.source or payload.get("source") or "other",
                        campaign=batch.campaign,
                        campaign_name=batch.campaign_name or payload.get("campaign_name") or "",
                        import_batch=batch,
                        import_row_number=row.row_number,
                    )
                    _apply_payload(lead, payload, batch)
                    lead.priority_score = score_lead(lead)
                    lead.save()
                    if assignee:
                        record_assignment(
                            lead,
                            assigned_to=assignee,
                            assigned_by=user,
                            previous_user=None,
                            source=LeadAssignment.Source.IMPORT,
                        )
                    else:
                        apply_assignment_rules(lead, user)
                    log_activity_row(lead, LeadActivity.Kind.IMPORT, f"Imported from {batch.batch_number}", user=user)
                    row.lead = lead
                    row.status = LeadImportRow.Status.IMPORTED
                    row.save(update_fields=["lead", "status"])
                    success += 1
            batch.success_count = success
            batch.duplicate_count = dup
            batch.failed_count = failed
            batch.status = LeadImportBatch.Status.COMPLETED
            batch.save()
            notify(user, "import", "Bulk import completed", f"{batch.batch_number}: {success} imported", link="/crm/imports")
            if failed:
                notify(user, "import", "Import had failed rows", f"{failed} failed in {batch.batch_number}", link="/crm/imports")
        except Exception as exc:
            batch.status = LeadImportBatch.Status.FAILED
            batch.error_message = str(exc)
            batch.save(update_fields=["status", "error_message"])
            notify(user, "import", "Import failed", str(exc), link="/crm/imports")
            raise ValidationError(str(exc))
        return Response({"batch": LeadImportBatchSerializer(batch).data})

    @action(detail=False, methods=["post"])
    def bulk_assign(self, request):
        if not (request.user.is_admin or request.user.is_manager):
            raise PermissionDenied("Only admin or sales manager can assign leads.")
        ids = request.data.get("lead_ids") or []
        try:
            assignee_id = int(request.data.get("assigned_to") or 0)
        except (TypeError, ValueError):
            assignee_id = 0
        assigned_to = User.objects.filter(pk=assignee_id).first()
        dept = Department.objects.filter(pk=request.data.get("department")).first() if request.data.get("department") else None
        if not assigned_to:
            raise ValidationError("Select a sales executive.")
        if not ids:
            raise ValidationError("Select at least one lead.")
        allowed = list(self.get_queryset().filter(id__in=ids).values_list("pk", flat=True))
        count = 0
        with transaction.atomic():
            for lead in Lead.objects.select_for_update().filter(pk__in=allowed):
                prev = lead.assigned_to
                rec = record_assignment(
                    lead,
                    assigned_to=assigned_to,
                    assigned_by=request.user,
                    previous_user=prev,
                    department=dept,
                    remarks=request.data.get("remarks") or "",
                    source=LeadAssignment.Source.BULK,
                )
                if not rec:
                    continue
                log_activity_row(
                    lead,
                    LeadActivity.Kind.ASSIGNED,
                    f"Assigned to {assigned_to.name}",
                    f"By {request.user.name}",
                    user=request.user,
                )
                notify(assigned_to, "assign", f"Lead assigned {lead.lead_number}", lead.company_name, link=f"/crm/leads/{lead.id}")
                count += 1
        return Response(
            {
                "assigned": count,
                "assigned_to": assigned_to.name,
                "assigned_to_id": assigned_to.id,
                "date": timezone.localdate().isoformat(),
            }
        )

    @action(detail=False, methods=["get"])
    def assignment_log(self, request):
        """Who got how many leads, on which date, assigned by whom."""
        if not (request.user.is_admin or request.user.is_manager or getattr(request.user, "is_md", False)):
            raise PermissionDenied("Only admin or manager can view assignment history.")
        qs = LeadAssignment.objects.select_related("assigned_to", "assigned_by", "previous_user", "lead", "lead__category")
        has_source = table_has_column("enterprise_leadassignment", "source")
        if not has_source:
            qs = qs.defer("source")
        date_from = request.query_params.get("date_from")
        date_to = request.query_params.get("date_to")
        assigned_to = request.query_params.get("assigned_to")
        source = request.query_params.get("source")
        category_slug = request.query_params.get("category_slug")
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        if assigned_to:
            qs = qs.filter(assigned_to_id=assigned_to)
        if source and has_source:
            qs = qs.filter(source=source)
        if category_slug:
            qs = qs.filter(lead__category__slug=category_slug)
        summary = list(
            qs.annotate(day=TruncDate("created_at"))
            .values("day", "assigned_to_id", "assigned_to__name", "assigned_by_id", "assigned_by__name")
            .annotate(count=Count("id"))
            .order_by("-day", "-count")[:200]
        )
        by_person = list(
            qs.values("assigned_to_id", "assigned_to__name")
            .annotate(count=Count("id"))
            .order_by("-count")[:50]
        )
        today = timezone.localdate()
        today_qs = LeadAssignment.objects.filter(created_at__date=today)
        today_by_person = list(
            today_qs.values("assigned_to_id", "assigned_to__name")
            .annotate(count=Count("id"))
            .order_by("-count")
        )
        recent = [
            {
                "id": a.id,
                "date": timezone.localtime(a.created_at).strftime("%Y-%m-%d"),
                "time": timezone.localtime(a.created_at).strftime("%H:%M"),
                "lead_id": a.lead_id,
                "lead_number": a.lead.lead_number if a.lead else "",
                "company_name": a.lead.company_name if a.lead else "",
                "category": a.lead.category.name if a.lead and a.lead.category else "",
                "assigned_to": a.assigned_to.name if a.assigned_to else "",
                "assigned_to_id": a.assigned_to_id,
                "assigned_by": a.assigned_by.name if a.assigned_by else "",
                "previous": a.previous_user.name if a.previous_user else "",
                "source": None if not has_source else a.source,
                "assigned_at": timezone.localtime(a.created_at).isoformat(),
            }
            for a in qs.order_by("-created_at")[:80]
        ]
        unassigned_qs = scoped_leads(request.user).filter(assigned_to__isnull=True)
        unassigned_total = unassigned_qs.count()
        unassigned_by_category = [
            {
                "slug": row["category__slug"] or "",
                "name": row["category__name"] or "Uncategorised",
                "count": row["count"],
            }
            for row in unassigned_qs.values("category__slug", "category__name").annotate(count=Count("id")).order_by("-count")
        ]
        today_by_category = [
            {
                "slug": row["lead__category__slug"] or "",
                "name": row["lead__category__name"] or "Uncategorised",
                "count": row["count"],
            }
            for row in today_qs.values("lead__category__slug", "lead__category__name").annotate(count=Count("id")).order_by("-count")
        ]
        return Response(
            {
                "today": today.isoformat(),
                "unassigned_total": unassigned_total,
                "unassigned_by_category": unassigned_by_category,
                "today_by_category": today_by_category,
                "today_total": today_qs.count(),
                "today_by_person": today_by_person,
                "summary": [
                    {
                        "date": (row["day"].isoformat() if row["day"] else ""),
                        "assigned_to_id": row["assigned_to_id"],
                        "assigned_to": row["assigned_to__name"] or "Unassigned",
                        "assigned_by_id": row["assigned_by_id"],
                        "assigned_by": row["assigned_by__name"] or "—",
                        "count": row["count"],
                    }
                    for row in summary
                ],
                "by_person": [
                    {
                        "assigned_to_id": row["assigned_to_id"],
                        "assigned_to": row["assigned_to__name"] or "Unassigned",
                        "count": row["count"],
                    }
                    for row in by_person
                ],
                "recent": recent,
            }
        )

    @action(detail=False, methods=["get"])
    def reports(self, request):
        qs = self.filter_queryset(self.get_queryset())
        kind = request.query_params.get("kind") or "all"
        fmt = request.query_params.get("format") or "json"
        rows = qs.select_related("category", "assigned_to", "created_by", "campaign")
        if kind == "converted":
            rows = rows.filter(status=Lead.Status.WON)
        elif kind == "lost":
            rows = rows.filter(status=Lead.Status.LOST)
        data = [
            {
                "lead_number": l.lead_number,
                "category": l.category.name if l.category else "",
                "company_name": l.company_name,
                "contact_person": l.contact_person,
                "mobile": l.mobile,
                "source": l.source,
                "campaign": l.campaign_name,
                "status": l.status,
                "heat": l.heat,
                "assigned_to": l.assigned_to.name if l.assigned_to else "",
                "uploaded_by": l.created_by.name if l.created_by else "",
                "created_at": l.created_at,
            }
            for l in rows[:8000]
        ]
        if fmt in ("xlsx", "csv"):
            headers = list(data[0].keys()) if data else ["lead_number"]
            if fmt == "csv":
                buf = io.StringIO()
                w = csv.DictWriter(buf, fieldnames=headers)
                w.writeheader()
                for r in data:
                    w.writerow(r)
                res = HttpResponse(buf.getvalue(), content_type="text/csv")
                res["Content-Disposition"] = 'attachment; filename="crm-report.csv"'
                return res
            return _excel("crm-report.xlsx", headers, [list(r.values()) for r in data])
        return Response({"count": len(data), "results": data[:500]})


class LeadImportBatchViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = LeadImportBatchSerializer
    permission_classes = [CanManageLeads]
    filterset_fields = ["status", "category", "uploaded_by"]

    def get_queryset(self):
        qs = LeadImportBatch.objects.select_related("uploaded_by", "category")
        user = self.request.user
        if user.is_digital_marketing:
            return qs.filter(uploaded_by=user)
        if not user.can_view_all_leads:
            return qs.filter(uploaded_by=user)
        return qs

    @action(detail=True, methods=["get"])
    def sheet(self, request, pk=None):
        batch = self.get_object()
        rows = list(batch.rows.select_related("lead").all())
        columns = []
        seen = set()
        for r in rows:
            for key in r.payload or {}:
                if key not in seen:
                    seen.add(key)
                    columns.append(key)
        data = []
        for r in rows:
            payload = r.payload or {}
            data.append(
                {
                    "id": r.id,
                    "lead": r.lead_id,
                    "lead_number": r.lead.lead_number if r.lead else "",
                    "row_number": r.row_number,
                    "row_status": r.status,
                    "error": r.error,
                    **{k: payload.get(k, "") for k in columns},
                }
            )
        return Response({"batch": LeadImportBatchSerializer(batch).data, "columns": columns, "rows": data})

    @action(detail=True, methods=["get"])
    def rows(self, request, pk=None):
        batch = self.get_object()
        status = request.query_params.get("status")
        qs = batch.rows.all()
        if status:
            qs = qs.filter(status=status)
        return Response(LeadImportRowSerializer(qs[:1000], many=True).data)

    @action(detail=True, methods=["get"])
    def failed(self, request, pk=None):
        batch = self.get_object()
        rows = batch.rows.filter(status__in=["failed", "duplicate", "skipped"])
        headers = ["row_number", "status", "error"]
        payload_keys = sorted({k for r in rows for k in (r.payload or {}).keys()})
        headers += payload_keys
        data = []
        for r in rows:
            line = [r.row_number, r.status, r.error] + [(r.payload or {}).get(k, "") for k in payload_keys]
            data.append(line)
        return _excel(f"{batch.batch_number}-failed.xlsx", headers, data)


class FollowUpViewSet(viewsets.ModelViewSet):
    serializer_class = LeadFollowUpSerializer
    permission_classes = [CanManageLeads]
    filterset_fields = ["is_done", "assigned_to"]

    def get_queryset(self):
        leads = scoped_leads(self.request.user)
        qs = LeadFollowUp.objects.filter(lead__in=leads).select_related("lead", "assigned_to", "created_by")
        bucket = self.request.query_params.get("bucket")
        today = timezone.localdate()
        if bucket == "today":
            qs = qs.filter(is_done=False, due_at__date=today)
        elif bucket == "upcoming":
            qs = qs.filter(is_done=False, due_at__date__gt=today)
        elif bucket == "overdue":
            qs = qs.filter(is_done=False, due_at__date__lt=today)
        elif bucket == "completed":
            qs = qs.filter(is_done=True)
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        lead = serializer.validated_data.get("lead")
        assert_lead_in_scope(user, lead)
        serializer.save(
            created_by=user,
            assigned_to=serializer.validated_data.get("assigned_to") or getattr(lead, "assigned_to", None),
        )

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        fu = self.get_object()
        fu.is_done = True
        fu.outcome = request.data.get("outcome") or fu.outcome
        fu.completed_at = timezone.now()
        next_due = request.data.get("next_due_at")
        if next_due:
            fu.next_due_at = parse_datetime(next_due) or fu.next_due_at
            LeadFollowUp.objects.create(
                lead=fu.lead,
                due_at=fu.next_due_at,
                notes=request.data.get("next_notes") or "",
                assigned_to=fu.assigned_to,
                created_by=request.user,
            )
            fu.lead.next_follow_up = fu.next_due_at
            fu.lead.save(update_fields=["next_follow_up"])
        fu.save()
        return Response(LeadFollowUpSerializer(fu).data)


class SalesTeamViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = DepartmentTeamSerializer
    permission_classes = [IsInternalUser]
    pagination_class = None
    queryset = Department.objects.all()

    @action(detail=False, methods=["get"])
    def performance(self, request):
        qs = scoped_leads(request.user)
        slug = request.query_params.get("category_slug")
        if slug:
            qs = qs.filter(category__slug=slug)
        users = (
            qs.exclude(assigned_to=None)
            .values("assigned_to__id", "assigned_to__name", "assigned_to__role")
            .annotate(
                total=Count("id"),
                contacted=Count("id", filter=Q(status=Lead.Status.CONTACTED)),
                interested=Count("id", filter=Q(status=Lead.Status.INTERESTED)),
                converted=Count("id", filter=Q(status=Lead.Status.WON)),
                lost=Count("id", filter=Q(status=Lead.Status.LOST)),
            )
        )
        data = []
        for row in users:
            total = row["total"] or 0
            converted = row["converted"] or 0
            data.append(
                {
                    **row,
                    "conversion_rate": round((converted / total) * 100, 1) if total else 0,
                }
            )
        return Response(data)


def _read_tabular(upload, name):
    if name.endswith(".csv"):
        text = upload.read().decode("utf-8-sig", errors="replace")
        reader = csv.reader(io.StringIO(text))
        rows = list(reader)
        if not rows:
            return [], []
        return rows[1:], rows[0]
    wb = load_workbook(upload, read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return [], []
    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    data = []
    for row in rows[1:]:
        if row is None or all(v is None or str(v).strip() == "" for v in row):
            continue
        data.append(list(row))
    return data, headers


def _validate_import_row(payload, category=None):
    mobile = valid_mobile(payload.get("mobile"))
    if not mobile:
        return "failed", "Valid mobile number is required"
    payload["mobile"] = mobile
    if not (payload.get("company_name") or payload.get("contact_person") or payload.get("student_name")):
        return "failed", "Company / customer / student name is required"
    email = (payload.get("email") or payload.get("student_email") or "").strip()
    if email and not EMAIL_RE.match(email):
        return "failed", "Invalid email"
    if category:
        missing = missing_required_category_fields(category.slug, payload)
        if missing:
            return "failed", f"Required: {', '.join(missing)}"
    return "valid", ""


def _apply_payload(lead, payload, batch):
    lead.company_name = payload.get("company_name") or payload.get("business_name") or payload.get("student_name") or lead.company_name or "Lead"
    lead.contact_person = payload.get("contact_person") or payload.get("student_name") or payload.get("parent_name") or lead.contact_person or lead.company_name
    lead.mobile = valid_mobile(payload.get("mobile")) or lead.mobile
    lead.alternate_mobile = valid_mobile(payload.get("alternate_mobile") or payload.get("parent_mobile")) or lead.alternate_mobile
    lead.whatsapp = valid_mobile(payload.get("whatsapp")) or lead.whatsapp or lead.mobile
    lead.email = payload.get("email") or payload.get("student_email") or lead.email or ""
    lead.city = payload.get("city") or payload.get("student_city") or lead.city or ""
    lead.state = payload.get("state") or payload.get("student_state") or lead.state or ""
    lead.pincode = payload.get("pincode") or lead.pincode or ""
    lead.address = payload.get("address") or lead.address or ""
    lead.lead_type = payload.get("lead_type") or lead.lead_type or ""
    lead.product_interest = payload.get("product_interest") or payload.get("scooter_model") or payload.get("interested_course") or lead.product_interest or ""
    lead.quantity_required = payload.get("quantity_required") or payload.get("expected_quantity") or payload.get("required_quantity") or lead.quantity_required or ""
    lead.expected_budget = payload.get("expected_budget") or payload.get("target_price") or payload.get("budget") or lead.expected_budget or ""
    heat = (payload.get("heat") or payload.get("lead_priority") or lead.heat or "warm").lower()
    lead.heat = heat if heat in ("hot", "warm", "cold") else "warm"
    lead.notes = payload.get("notes") or lead.notes or ""
    extra = dict(lead.category_data or {})
    for k, v in payload.items():
        if k not in CORE_KEYS:
            extra[k] = v
    lead.category_data = extra
    if batch.category_id:
        lead.category = batch.category
    if batch.source:
        lead.source = batch.source
    if batch.campaign_id:
        lead.campaign = batch.campaign
    if batch.campaign_name:
        lead.campaign_name = batch.campaign_name
