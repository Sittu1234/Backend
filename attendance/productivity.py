"""Read-only daily attendance + CRM productivity (Phase 5).

Does not create or update Attendance, LeaveRequest, or CompanyEvent rows.
Missing attendance is `unmarked`, never inferred as absent.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO

from django.http import HttpResponse
from openpyxl import Workbook

from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date

from accounts.models import User
from company.models import CompanyEvent
from enterprise.kpi import (
    CONNECTED_OUTCOME,
    confirmed_invoices,
    conversion_employee_id,
    dealer_attribution_map,
    invoice_net,
    money,
)
from enterprise.models import LeadAssignment, LeadCall, LeadConversion, LeadFollowUp, LeaveRequest, Payment

from .models import Attendance
from .services import staff_queryset

SALES_TEAM_ROLES = [User.Role.SALES, User.Role.COUNSELLING, User.Role.MANAGER]


def productivity_employees(viewer):
    internal = User.objects.filter(is_active=True).exclude(role=User.Role.DEALER)
    if viewer.is_admin or getattr(viewer, "is_md", False):
        return internal
    if viewer.is_hr:
        return staff_queryset(viewer)
    if viewer.is_manager:
        return internal.filter(role__in=SALES_TEAM_ROLES)
    return internal.filter(pk=viewer.pk)


def _parse_bounds(date_from, date_to):
    today = timezone.localdate()
    start = parse_date(str(date_from)) if date_from else today
    end = parse_date(str(date_to)) if date_to else start or today
    if start is None:
        start = today
    if end is None:
        end = start
    if end < start:
        start, end = end, start
    if (end - start).days > 62:
        end = start + timedelta(days=62)
    return start, end


def _local_date(value):
    if value is None:
        return None
    if isinstance(value, date) and not hasattr(value, "hour"):
        return value
    try:
        return timezone.localtime(value).date()
    except Exception:
        if hasattr(value, "date"):
            return value.date()
    return None


def _clock(value):
    if not value:
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%H:%M")
    raw = str(value)
    return raw[:5] if len(raw) >= 5 else raw


def _working_minutes(check_in, check_out, stored=None):
    if stored:
        return int(stored)
    if not check_in or not check_out:
        return None
    try:
        start = datetime.combine(date.today(), check_in)
        end = datetime.combine(date.today(), check_out)
    except Exception:
        return None
    if end < start:
        end += timedelta(days=1)
    return int((end - start).total_seconds() // 60)


def _hours_label(minutes):
    if minutes is None:
        return None
    return f"{minutes // 60}h {minutes % 60:02d}m"


def _bucket():
    return {
        "calls": 0,
        "connected": 0,
        "followups_completed": 0,
        "followups_pending": 0,
        "assigned": set(),
        "won": 0,
        "revenue": Decimal("0"),
        "collections": Decimal("0"),
        "crm_events": 0,
    }


def build_daily_productivity(viewer, date_from="", date_to="", employee_id=None, department=""):
    start, end = _parse_bounds(date_from, date_to)
    employees = productivity_employees(viewer).select_related("hr_profile__department")
    if employee_id:
        try:
            employees = employees.filter(pk=int(employee_id))
        except (TypeError, ValueError):
            employees = employees.none()
    dept_q = (department or "").strip()
    if dept_q:
        if dept_q.isdigit():
            employees = employees.filter(
                Q(hr_profile__department_id=int(dept_q)) | Q(hr_profile__department__name__icontains=dept_q)
            )
        else:
            employees = employees.filter(hr_profile__department__name__icontains=dept_q)
    employees = list(employees.order_by("name", "id"))
    emp_ids = [e.id for e in employees]

    att_map = {}
    if emp_ids:
        for rec in Attendance.objects.filter(user_id__in=emp_ids, date__gte=start, date__lte=end):
            att_map[(rec.user_id, rec.date)] = rec

    holidays = defaultdict(list)
    events = CompanyEvent.objects.filter(kind=CompanyEvent.Kind.HOLIDAY, is_active=True)
    for ev in events:
        a = ev.date
        b = ev.end_date or ev.date
        cur = a
        while cur <= b:
            if start <= cur <= end:
                holidays[cur].append({"title": ev.title, "kind": ev.kind})
            cur += timedelta(days=1)

    leaves = defaultdict(list)
    if emp_ids:
        lqs = LeaveRequest.objects.filter(
            user_id__in=emp_ids,
            status=LeaveRequest.Status.APPROVED,
            start_date__lte=end,
            end_date__gte=start,
        )
        for lv in lqs:
            cur = lv.start_date
            while cur <= lv.end_date:
                if start <= cur <= end:
                    leaves[(lv.user_id, cur)].append(
                        {
                            "request_number": lv.request_number,
                            "kind": lv.kind,
                            "kind_label": lv.get_kind_display(),
                            "start_date": lv.start_date.isoformat(),
                            "end_date": lv.end_date.isoformat(),
                            "days": str(lv.days),
                        }
                    )
                cur += timedelta(days=1)

    crm = defaultdict(_bucket)
    if emp_ids:
        for row in LeadAssignment.objects.filter(
            assigned_to_id__in=emp_ids,
            lead__is_deleted=False,
            created_at__date__gte=start,
            created_at__date__lte=end,
        ).only("assigned_to_id", "lead_id", "created_at"):
            day = _local_date(row.created_at)
            if not day:
                continue
            b = crm[(row.assigned_to_id, day)]
            b["assigned"].add(row.lead_id)
            b["crm_events"] += 1

        for call in LeadCall.objects.filter(
            employee_id__in=emp_ids, called_at__date__gte=start, called_at__date__lte=end
        ).only("employee_id", "called_at", "outcome"):
            day = _local_date(call.called_at)
            if not day:
                continue
            b = crm[(call.employee_id, day)]
            b["calls"] += 1
            b["crm_events"] += 1
            if call.outcome == CONNECTED_OUTCOME:
                b["connected"] += 1

        fu_qs = LeadFollowUp.objects.filter(assigned_to_id__in=emp_ids)
        for fu in fu_qs.filter(is_done=True).filter(
            Q(completed_at__date__gte=start, completed_at__date__lte=end)
            | Q(completed_at__isnull=True, updated_at__date__gte=start, updated_at__date__lte=end)
        ):
            stamp = fu.completed_at or fu.updated_at
            day = _local_date(stamp)
            if not day or day < start or day > end:
                continue
            b = crm[(fu.assigned_to_id, day)]
            b["followups_completed"] += 1
            b["crm_events"] += 1
        for fu in fu_qs.filter(is_done=False, due_at__date__gte=start, due_at__date__lte=end):
            day = _local_date(fu.due_at)
            if not day:
                continue
            b = crm[(fu.assigned_to_id, day)]
            b["followups_pending"] += 1
            b["crm_events"] += 1

        for conv in LeadConversion.objects.filter(
            created_at__date__gte=start, created_at__date__lte=end
        ).select_related("lead"):
            eid = conversion_employee_id(conv)
            if eid not in emp_ids:
                continue
            day = _local_date(conv.created_at)
            if not day:
                continue
            b = crm[(eid, day)]
            b["won"] += 1
            b["crm_events"] += 1

        mapping = dealer_attribution_map()
        for inv in confirmed_invoices(start.isoformat(), end.isoformat()).only(
            "id", "customer_id", "grand_total", "gst_amount", "tax_invoice_date"
        ):
            info = mapping.get(inv.customer_id)
            if not info or info["employee_id"] not in emp_ids:
                continue
            day = inv.tax_invoice_date
            if not day or day < start or day > end:
                continue
            b = crm[(info["employee_id"], day)]
            b["revenue"] += invoice_net(inv)
            b["crm_events"] += 1

        pay_qs = Payment.objects.filter(received_on__gte=start, received_on__lte=end).select_related("invoice")
        for p in pay_qs:
            customer_id = p.customer_id
            if p.invoice_id:
                customer_id = p.invoice.customer_id or customer_id
            info = mapping.get(customer_id)
            if not info or info["employee_id"] not in emp_ids:
                continue
            day = p.received_on
            b = crm[(info["employee_id"], day)]
            b["collections"] += Decimal(p.amount or 0)
            b["crm_events"] += 1

    rows = []
    summary = {
        "total_employees": len(employees),
        "present": 0,
        "absent": 0,
        "on_leave": 0,
        "late_arrivals": 0,
        "unmarked": 0,
        "total_working_minutes": 0,
        "total_calls": 0,
        "total_followups": 0,
        "total_won_leads": 0,
        "actual_sales_revenue": 0.0,
        "collections": 0.0,
    }
    on_leave_people = set()
    day_count = (end - start).days + 1

    for emp in employees:
        dept = ""
        try:
            if emp.hr_profile and emp.hr_profile.department_id:
                dept = emp.hr_profile.department.name
        except Exception:
            dept = ""
        cur = start
        while cur <= end:
            rec = att_map.get((emp.id, cur))
            metrics = crm[(emp.id, cur)]
            leave_info = leaves.get((emp.id, cur), [])
            holiday_info = holidays.get(cur, [])
            if rec:
                status = rec.status or Attendance.Status.PRESENT
                if not rec.check_in and not rec.check_out and status == Attendance.Status.PRESENT:
                    status = "unmarked"
                cin = rec.check_in
                cout = rec.check_out
                mins = _working_minutes(cin, cout, rec.working_minutes if rec.check_in and rec.check_out else None)
                is_late = bool(rec.is_late)
                late_minutes = int(rec.late_minutes or 0) if rec.check_in else None
                attendance_available = True
            else:
                status = "unmarked"
                cin = cout = None
                mins = None
                is_late = None
                late_minutes = None
                attendance_available = False

            assigned = len(metrics["assigned"])
            calls = metrics["calls"]
            connected = metrics["connected"]
            fu_done = metrics["followups_completed"]
            fu_pend = metrics["followups_pending"]
            won = metrics["won"]
            revenue = money(metrics["revenue"])
            collections = money(metrics["collections"])
            crm_recorded = metrics["crm_events"] > 0

            if status == "present" or status == "half_day":
                summary["present"] += 1
            elif status == "absent":
                summary["absent"] += 1
            elif status == "unmarked":
                summary["unmarked"] += 1
            if leave_info:
                on_leave_people.add(emp.id)
            if is_late:
                summary["late_arrivals"] += 1
            if mins:
                summary["total_working_minutes"] += mins
            summary["total_calls"] += calls
            summary["total_followups"] += fu_done + fu_pend
            summary["total_won_leads"] += won
            summary["actual_sales_revenue"] += revenue
            summary["collections"] += collections

            rows.append(
                {
                    "date": cur.isoformat(),
                    "employee_id_pk": emp.id,
                    "employee_id": emp.employee_id or "",
                    "employee_name": emp.name,
                    "user_role": emp.role,
                    "department": dept,
                    "attendance_status": status,
                    "attendance_available": attendance_available,
                    "check_in": _clock(cin),
                    "check_out": _clock(cout),
                    "working_minutes": mins,
                    "working_hours": _hours_label(mins),
                    "is_late": is_late,
                    "late_minutes": late_minutes,
                    "calls_made": calls,
                    "connected_calls": connected,
                    "followups_completed": fu_done,
                    "followups_pending": fu_pend,
                    "leads_assigned": assigned,
                    "leads_won": won,
                    "actual_sales_revenue": revenue,
                    "collections_received": collections,
                    "crm_recorded": crm_recorded,
                    "on_leave": bool(leave_info),
                    "leave": leave_info[0] if leave_info else None,
                    "is_holiday": bool(holiday_info),
                    "holiday": holiday_info[0] if holiday_info else None,
                    "holidays": holiday_info,
                }
            )
            cur += timedelta(days=1)

    summary["on_leave"] = len(on_leave_people)
    summary["total_working_hours"] = _hours_label(summary["total_working_minutes"]) or "0h 00m"
    summary["actual_sales_revenue"] = money(summary["actual_sales_revenue"])
    summary["collections"] = money(summary["collections"])
    summary["day_count"] = day_count

    departments = sorted({r["department"] for r in rows if r["department"]})
    people = [{"id": e.id, "name": e.name, "employee_id": e.employee_id or "", "role": e.role} for e in employees]
    return {
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "rows": rows,
        "summary": summary,
        "employees": people,
        "departments": departments,
        "notes": {
            "unmarked": "No Attendance row. Not counted as absent.",
            "leave_holiday": "Approved leave and holidays are displayed only; Attendance is not auto-updated.",
            "actual_sales": "Invoiced tax-excluded revenue attributed via LeadConversion.",
            "connected_calls": "LeadCall.outcome == connected only.",
            "zero_vs_missing": "CRM zeros mean no matching activity that day. Attendance nulls mean unmarked.",
        },
    }


def productivity_excel_rows(payload):
    headers = [
        "Date",
        "Employee",
        "Employee ID",
        "Department",
        "Attendance",
        "Check In",
        "Check Out",
        "Working Hours",
        "Late",
        "Late Minutes",
        "Calls Made",
        "Connected Calls",
        "Follow-ups Completed",
        "Follow-ups Pending",
        "Leads Assigned",
        "Leads Won",
        "Actual Sales Revenue",
        "Collections Received",
        "On Leave",
        "Leave Kind",
        "Leave Request",
        "Holiday",
        "CRM Recorded",
    ]
    rows = []
    for r in payload["rows"]:
        leave = r.get("leave") or {}
        holiday = r.get("holiday") or {}
        late = r.get("is_late")
        rows.append(
            [
                r["date"],
                r["employee_name"],
                r["employee_id"],
                r["department"],
                r["attendance_status"],
                r["check_in"] or "",
                r["check_out"] or "",
                r["working_hours"] or "",
                "" if late is None else ("Yes" if late else "No"),
                "" if r.get("late_minutes") is None else r["late_minutes"],
                r["calls_made"],
                r["connected_calls"],
                r["followups_completed"],
                r["followups_pending"],
                r["leads_assigned"],
                r["leads_won"],
                r["actual_sales_revenue"],
                r["collections_received"],
                "Yes" if r.get("on_leave") else "No",
                leave.get("kind_label") or "",
                leave.get("request_number") or "",
                holiday.get("title") or "",
                "Yes" if r.get("crm_recorded") else "No",
            ]
        )
    return headers, rows


def productivity_excel_response(payload):
    headers, rows = productivity_excel_rows(payload)
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(list(row))
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    res = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    res["Content-Disposition"] = 'attachment; filename="daily-productivity.xlsx"'
    return res
