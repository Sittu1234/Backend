from datetime import datetime

from django.db.models import Q
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from accounts.models import User
from accounts.permissions import IsInternalUser

from .models import DailyWorkReport

MAX_BODY = 8000


def _parse_date(value):
    if not value:
        return timezone.localdate()
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _scope_users(user):
    qs = User.objects.filter(is_active=True).exclude(role=User.Role.DEALER)
    if user.is_admin or user.is_md:
        return qs, "all"
    if user.is_manager:
        return qs.filter(Q(pk=user.pk) | Q(manager=user)), "team"
    return qs.filter(pk=user.pk), "own"


def _serialize(report):
    person = report.user
    return {
        "id": report.id,
        "user_id": person.id,
        "name": person.name,
        "employee_id": person.employee_id or "",
        "role": person.role,
        "body": report.body,
        "updated_at": timezone.localtime(report.updated_at).isoformat(),
    }


@api_view(["GET", "POST"])
@permission_classes([IsInternalUser])
def work_reports(request):
    report_date = _parse_date(request.data.get("date") if request.method == "POST" else request.query_params.get("date"))
    if report_date is None:
        return Response({"detail": "Use date as YYYY-MM-DD."}, status=400)

    if request.method == "POST":
        body = str(request.data.get("body") or "").strip()
        if not body:
            return Response({"detail": "Write the work you did."}, status=400)
        if len(body) > MAX_BODY:
            return Response({"detail": "Report is too long."}, status=400)
        report, _created = DailyWorkReport.objects.update_or_create(
            user=request.user,
            report_date=report_date,
            defaults={"body": body},
        )
        report.user = request.user
        return Response(_serialize(report))

    people, scope = _scope_users(request.user)
    reports = (
        DailyWorkReport.objects.filter(report_date=report_date, user__in=people)
        .select_related("user")
        .order_by("user__name")
    )
    submitted_ids = {item.user_id for item in reports}
    pending = []
    if scope != "own":
        pending = [
            {
                "user_id": person.id,
                "name": person.name,
                "employee_id": person.employee_id or "",
                "role": person.role,
            }
            for person in people.order_by("name")
            if person.id not in submitted_ids
        ]
    mine = next((item for item in reports if item.user_id == request.user.id), None)
    return Response(
        {
            "date": report_date.isoformat(),
            "scope": scope,
            "mine": _serialize(mine) if mine else None,
            "reports": [_serialize(item) for item in reports],
            "pending": pending,
        }
    )


@api_view(["GET"])
@permission_classes([IsInternalUser])
def work_report_calendar(request):
    try:
        year = int(request.query_params.get("year") or timezone.localdate().year)
        month = int(request.query_params.get("month") or timezone.localdate().month)
    except ValueError:
        return Response({"detail": "Use year and month as numbers."}, status=400)
    if month < 1 or month > 12:
        return Response({"detail": "Month must be 1 to 12."}, status=400)
    people, _scope = _scope_users(request.user)
    dates = (
        DailyWorkReport.objects.filter(user__in=people, report_date__year=year, report_date__month=month)
        .values_list("report_date", flat=True)
        .distinct()
        .order_by("report_date")
    )
    return Response({"dates": [item.isoformat() for item in dates]})
