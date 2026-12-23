"""Read-only monthly attendance sheet.

Does not create Attendance rows. Unmarked days stay unmarked (not inferred absent).
Sundays and CompanyEvent holidays are display-only overlays unless a punch/status exists.
"""

from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta
from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from accounts.models import User
from company.models import CompanyEvent
from enterprise.models import LeaveRequest

from .models import Attendance, AttendanceEvent
from .geo import reverse_geocode
from .services import can_review_attendance, gps_schema_ready, staff_queryset

WEEKDAY = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

MARK = {
    "present": "P",
    "absent": "A",
    "half_day": "HD",
    "leave": "L",
    "holiday": "H",
    "weekly_off": "Su",
    "sunday": "Su",
    "unmarked": "—",
    "future": "",
}


def _month_bounds(year, month):
    today = timezone.localdate()
    try:
        year = int(year or today.year)
        month = int(month or today.month)
    except (TypeError, ValueError):
        year, month = today.year, today.month
    if month < 1 or month > 12:
        month = today.month
    if year < 2000 or year > 2100:
        year = today.year
    last = monthrange(year, month)[1]
    start = date(year, month, 1)
    end = date(year, month, last)
    return year, month, start, end, today


def _employees(viewer, employee_id=None):
    if can_review_attendance(viewer):
        qs = staff_queryset(viewer)
    else:
        qs = User.objects.filter(pk=viewer.pk)
    if employee_id:
        try:
            qs = qs.filter(pk=int(employee_id))
        except (TypeError, ValueError):
            pass
    return list(qs.order_by("name", "id"))


def _clock(value):
    if not value:
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%H:%M")
    return str(value)[:5]


def _place(event):
    if not event:
        return ""
    address = (getattr(event, "address", "") or "").strip()
    if address and address != "Address unavailable":
        return address
    lat = getattr(event, "latitude", None)
    lng = getattr(event, "longitude", None)
    if lat is None or lng is None:
        return ""
    resolved = reverse_geocode(lat, lng)
    if resolved:
        event.address = resolved[:255]
        try:
            event.save(update_fields=["address"])
        except Exception:
            pass
        return resolved[:255]
    return f"{lat}, {lng}"


def build_month_sheet(viewer, year=None, month=None, employee_id=None):
    year, month, start, end, today = _month_bounds(year, month)
    employees = _employees(viewer, employee_id)
    emp_ids = [e.id for e in employees]

    days = []
    cur = start
    while cur <= end:
        days.append(
            {
                "date": cur.isoformat(),
                "day": cur.day,
                "weekday": WEEKDAY[cur.weekday()],
                "is_sunday": cur.weekday() == 6,
                "is_today": cur == today,
                "is_future": cur > today,
            }
        )
        cur += timedelta(days=1)

    holidays = {}
    events = CompanyEvent.objects.filter(kind=CompanyEvent.Kind.HOLIDAY, is_active=True)
    for ev in events:
        a = ev.date
        b = ev.end_date or ev.date
        d = a
        while d <= b:
            if start <= d <= end:
                holidays[d] = ev.title
            d += timedelta(days=1)

    for d in days:
        title = holidays.get(date.fromisoformat(d["date"]))
        d["is_holiday"] = bool(title)
        d["holiday"] = title or ""

    att_map = {}
    if emp_ids:
        for rec in Attendance.objects.filter(user_id__in=emp_ids, date__gte=start, date__lte=end):
            att_map[(rec.user_id, rec.date)] = rec

    loc_map = {}
    if emp_ids and gps_schema_ready():
        try:
            for ev in AttendanceEvent.objects.filter(
                user_id__in=emp_ids,
                date__gte=start,
                date__lte=end,
                event_type=AttendanceEvent.EventType.CHECK_IN,
            ):
                loc_map[(ev.user_id, ev.date)] = ev
        except Exception:
            loc_map = {}

    leaves = defaultdict(str)
    if emp_ids:
        lqs = LeaveRequest.objects.filter(
            user_id__in=emp_ids,
            status=LeaveRequest.Status.APPROVED,
            start_date__lte=end,
            end_date__gte=start,
        )
        for lv in lqs:
            d = lv.start_date
            while d <= lv.end_date:
                if start <= d <= end:
                    leaves[(lv.user_id, d)] = lv.get_kind_display()
                d += timedelta(days=1)

    rows = []
    totals = {"present": 0, "absent": 0, "leave": 0, "half_day": 0, "sunday": 0, "holiday": 0, "unmarked": 0}

    for emp in employees:
        cells = []
        counts = {"present": 0, "absent": 0, "leave": 0, "half_day": 0, "sunday": 0, "holiday": 0, "unmarked": 0}
        for meta in days:
            day = date.fromisoformat(meta["date"])
            rec = att_map.get((emp.id, day))
            punch = loc_map.get((emp.id, day))
            leave_kind = leaves.get((emp.id, day), "")
            status = ""
            mark = MARK["unmarked"]
            check_in = check_out = None

            if rec:
                status = rec.status or Attendance.Status.PRESENT
                if not rec.check_in and not rec.check_out and status == Attendance.Status.PRESENT:
                    status = "unmarked"
                check_in = _clock(rec.check_in)
                check_out = _clock(rec.check_out)
                if status == "weekly_off":
                    mark = MARK["sunday"]
                else:
                    mark = MARK.get(status, status[:2].upper() if status else "—")
            elif meta["is_future"]:
                status = "future"
                mark = ""
            elif meta["is_sunday"]:
                status = "sunday"
                mark = MARK["sunday"]
            elif meta["is_holiday"]:
                status = "holiday"
                mark = MARK["holiday"]
            elif leave_kind:
                status = "leave"
                mark = MARK["leave"]
            else:
                status = "unmarked"
                mark = MARK["unmarked"]

            if status in counts:
                counts[status] += 1
            cell = {
                "date": meta["date"],
                "day": meta["day"],
                "mark": mark,
                "status": status,
                "check_in": check_in,
                "check_out": check_out,
                "leave": leave_kind,
                "holiday": meta.get("holiday") or "",
                "is_sunday": meta["is_sunday"],
                "location": _place(punch) if check_in else "",
                "latitude": str(punch.latitude) if punch and punch.latitude is not None else None,
                "longitude": str(punch.longitude) if punch and punch.longitude is not None else None,
                "address": (punch.address or "") if punch else "",
            }
            cells.append(cell)

        for key in totals:
            totals[key] += counts.get(key, 0)
        rows.append(
            {
                "user": emp.id,
                "name": emp.name,
                "employee_id": emp.employee_id or "",
                "role": emp.role,
                "counts": counts,
                "cells": cells,
            }
        )

    return {
        "year": year,
        "month": month,
        "month_label": start.strftime("%B %Y"),
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "today": today.isoformat(),
        "days": days,
        "rows": rows,
        "totals": totals,
        "legend": [
            {"mark": "P", "label": "Present", "status": "present"},
            {"mark": "A", "label": "Absent (marked)", "status": "absent"},
            {"mark": "HD", "label": "Half day", "status": "half_day"},
            {"mark": "L", "label": "Leave", "status": "leave"},
            {"mark": "Su", "label": "Sunday / weekly off", "status": "sunday"},
            {"mark": "H", "label": "Holiday", "status": "holiday"},
            {"mark": "—", "label": "Not marked (not absent)", "status": "unmarked"},
        ],
        "notes": {
            "unmarked": "No punch and no attendance row. Not counted as absent.",
            "sunday": "Sundays show Su unless a punch or status was recorded that day.",
            "leave_holiday": "Approved leave and company holidays are display-only.",
        },
    }


def month_sheet_excel_response(payload):
    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance sheet"
    fills = {
        "present": PatternFill("solid", fgColor="BBF7D0"),
        "absent": PatternFill("solid", fgColor="FECDD3"),
        "half_day": PatternFill("solid", fgColor="FED7AA"),
        "leave": PatternFill("solid", fgColor="FDE68A"),
        "sunday": PatternFill("solid", fgColor="E0E7FF"),
        "weekly_off": PatternFill("solid", fgColor="E0E7FF"),
        "holiday": PatternFill("solid", fgColor="E9D5FF"),
        "unmarked": PatternFill("solid", fgColor="F1F5F9"),
    }
    days = payload["days"]
    headers = ["Employee", "Emp ID", "Present", "Absent", "Leave", "Sunday"] + [str(d["day"]) for d in days]
    ws.append(headers)
    ws.append(["", "", "", "", "", ""] + [d["weekday"][:2] for d in days])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="173B65")
    for row in payload["rows"]:
        values = [
            row["name"],
            row["employee_id"],
            row["counts"].get("present", 0),
            row["counts"].get("absent", 0),
            row["counts"].get("leave", 0),
            row["counts"].get("sunday", 0),
        ] + [c["mark"] for c in row["cells"]]
        ws.append(values)
        excel_row = ws.max_row
        for i, cell in enumerate(row["cells"]):
            fill = fills.get(cell["status"])
            if fill:
                ws.cell(excel_row, 7 + i).fill = fill
                ws.cell(excel_row, 7 + i).alignment = Alignment(horizontal="center")
    ws.freeze_panes = "G3"
    ws.column_dimensions["A"].width = 22

    loc = wb.create_sheet("Check-in locations")
    loc.append(["Employee", "Emp ID", "Date", "Check-in", "Location"])
    for cell in loc[1]:
        cell.font = Font(bold=True, color="173B65")
    for row in payload["rows"]:
        for cell in row["cells"]:
            if not cell.get("check_in"):
                continue
            loc.append([
                row["name"],
                row["employee_id"],
                cell["date"],
                cell["check_in"],
                cell.get("location") or "Location not saved",
            ])
    loc.column_dimensions["A"].width = 22
    loc.column_dimensions["C"].width = 14
    loc.column_dimensions["E"].width = 55

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    name = f"attendance-sheet-{payload['year']}-{payload['month']:02d}.xlsx"
    res = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    res["Content-Disposition"] = f'attachment; filename="{name}"'
    return res
