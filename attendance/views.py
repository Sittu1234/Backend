import csv
from datetime import datetime, timedelta
from io import StringIO

from django.db import connection
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response

from accounts.models import User
from accounts.permissions import IsAdmin, IsInternalUser
from activity.utils import log_activity
from enterprise.notify import notify

from .models import (
    Attendance,
    AttendanceCorrection,
    AttendanceEvent,
    AttendancePunchAttempt,
    AttendanceSettings,
    OfficeLocation,
)
from .serializers import (
    AttendanceCorrectionSerializer,
    AttendanceEventSerializer,
    AttendancePunchAttemptSerializer,
    AttendanceSerializer,
    AttendanceSettingsSerializer,
    OfficeLocationSerializer,
)
from .productivity import build_daily_productivity, productivity_excel_response
from .month_sheet import build_month_sheet, month_sheet_excel_response
from .services import (
    apply_correction,
    attendance_process,
    can_configure_attendance,
    can_review_attendance,
    gps_schema_ready,
    close_forgotten_checkouts,
    mark_attendance_event,
    record_punch,
    now_local,
    refresh_day,
    staff_queryset,
    today as today_date,
    _working_status,
)


def _now():
    return timezone.localtime()


def _today():
    return _now().date()


def _now_time():
    return _now().time().replace(microsecond=0)


class CanReviewAttendance(BasePermission):
    def has_permission(self, request, view):
        return can_review_attendance(request.user)


class CanConfigureAttendance(BasePermission):
    def has_permission(self, request, view):
        return can_configure_attendance(request.user)


class AttendanceViewSet(viewsets.ModelViewSet):
    serializer_class = AttendanceSerializer
    permission_classes = [IsInternalUser]
    filterset_fields = ["user", "date", "status"]
    ordering_fields = ["date", "check_in"]

    def get_queryset(self):
        try:
            if gps_schema_ready():
                qs = Attendance.objects.select_related("user", "marked_by", "office")
            else:
                qs = Attendance.objects.only(
                    "id",
                    "user",
                    "date",
                    "check_in",
                    "check_out",
                    "status",
                    "notes",
                    "marked_by",
                    "created_at",
                    "updated_at",
                ).select_related("user", "marked_by")
        except Exception:
            qs = Attendance.objects.only("id", "user", "date", "check_in", "check_out", "status", "notes", "created_at", "updated_at")
        user = self.request.user
        if can_review_attendance(user):
            if user.role == User.Role.MANAGER and not user.is_admin:
                return qs.filter(user__in=staff_queryset(user))
            return qs
        return qs.filter(user=user)

    def get_permissions(self):
        if self.action in ("create", "update", "partial_update", "destroy", "mark"):
            return [CanConfigureAttendance()]
        if self.action in ("check_in", "check_out", "midday"):
            return [IsInternalUser()]
        return [IsInternalUser()]

    def perform_create(self, serializer):
        rec = serializer.save(marked_by=self.request.user)
        log_activity(
            self.request.user,
            "create",
            "Attendance",
            rec.id,
            f"Marked {rec.user.name} {rec.status} on {rec.date}",
        )

    def _event_or_error(self, request, event_type):
        def _err(exc):
            detail = getattr(exc, "detail", exc)
            if isinstance(detail, dict):
                msg = detail.get("detail") or detail
                return str(msg[0] if isinstance(msg, (list, tuple)) and msg else msg)
            if isinstance(detail, (list, tuple)) and detail:
                return str(detail[0])
            return str(detail)

        try:
            connection.rollback()
        except Exception:
            pass
        try:
            if gps_schema_ready():
                rec, event = mark_attendance_event(
                    request,
                    event_type,
                    latitude=request.data.get("latitude"),
                    longitude=request.data.get("longitude"),
                    accuracy=request.data.get("accuracy"),
                )
                saved = AttendanceSerializer(rec).data
                saved["event"] = AttendanceEventSerializer(event).data
            else:
                saved = record_punch(request.user, event_type)
            try:
                log_activity(request.user, str(event_type), "Attendance", saved.get("id"), f"{event_type} {saved.get('date')}")
            except Exception:
                pass
            return Response(saved)
        except ValidationError as exc:
            return Response({"detail": _err(exc)}, status=400)
        except Exception as exc:
            try:
                connection.rollback()
            except Exception:
                pass
            return Response({"detail": f"Could not save attendance ({exc.__class__.__name__})."}, status=400)

    @action(detail=False, methods=["post"])
    def check_in(self, request):
        return self._event_or_error(request, "check_in")

    @action(detail=False, methods=["post"])
    def check_out(self, request):
        return self._event_or_error(request, "check_out")

    @action(detail=False, methods=["post"])
    def midday(self, request):
        return self._event_or_error(request, "midday")

    @action(detail=False, methods=["get"])
    def today(self, request):
        close_forgotten_checkouts()
        empty = {
            "attendance": None,
            "events": [],
            "settings": None,
            "offices": [],
            "server_time": now_local().isoformat(),
            "timezone": "Asia/Kolkata",
        }
        try:
            rec = self.get_queryset().filter(user=request.user, date=_today()).first()
            att = AttendanceSerializer(rec).data if rec else None
        except Exception:
            rec = None
            att = None
        if not gps_schema_ready():
            empty["attendance"] = att
            if att:
                empty.update({k: att[k] for k in ("check_in", "check_out", "status") if k in att})
            return Response(empty)
        try:
            events = AttendanceEvent.objects.filter(user=request.user, date=_today())
            settings = AttendanceSettings.load()
            offices = OfficeLocation.objects.filter(is_active=True)
            return Response(
                {
                    "attendance": att,
                    "events": AttendanceEventSerializer(events, many=True).data,
                    "settings": AttendanceSettingsSerializer(settings).data,
                    "offices": OfficeLocationSerializer(offices, many=True).data,
                    "server_time": now_local().isoformat(),
                    "timezone": "Asia/Kolkata",
                }
            )
        except Exception:
            empty["attendance"] = att
            return Response(empty)

    @action(detail=False, methods=["get"])
    def daily_productivity(self, request):
        close_forgotten_checkouts()
        payload = build_daily_productivity(
            request.user,
            date_from=request.query_params.get("date_from") or "",
            date_to=request.query_params.get("date_to") or "",
            employee_id=request.query_params.get("employee_id") or None,
            department=request.query_params.get("department") or "",
        )
        fmt = (request.query_params.get("export") or "").lower()
        if fmt in ("xlsx", "excel"):
            return productivity_excel_response(payload)
        return Response(payload)

    @action(detail=False, methods=["get"])
    def month_sheet(self, request):
        close_forgotten_checkouts()
        payload = build_month_sheet(
            request.user,
            year=request.query_params.get("year"),
            month=request.query_params.get("month"),
            employee_id=request.query_params.get("employee_id") or None,
        )
        fmt = (request.query_params.get("export") or "").lower()
        if fmt in ("xlsx", "excel"):
            return month_sheet_excel_response(payload)
        return Response(payload)

    @action(detail=False, methods=["get"], permission_classes=[CanReviewAttendance])
    def roster(self, request):
        close_forgotten_checkouts()
        from types import SimpleNamespace

        def _clock(value):
            if not value:
                return None
            if hasattr(value, "strftime"):
                return value.strftime("%H:%M:%S")
            return str(value)[:8]

        def _event_clock(event):
            marked = getattr(event, "marked_at", None) if event else None
            if not marked:
                return None
            try:
                return timezone.localtime(marked).strftime("%H:%M:%S")
            except Exception:
                return _clock(marked)

        raw = request.query_params.get("date") or _today().isoformat()
        try:
            day = datetime.strptime(str(raw)[:10], "%Y-%m-%d").date()
        except ValueError:
            day = _today()
        role = request.query_params.get("role")
        status_f = request.query_params.get("status")
        employee = request.query_params.get("employee")
        try:
            staff_qs = staff_queryset(request.user).select_related("hr_profile", "hr_profile__department").order_by("name")
            if role:
                staff_qs = staff_qs.filter(role=role)
            if employee:
                staff_qs = staff_qs.filter(pk=employee)
            staff = list(staff_qs)
        except Exception:
            try:
                connection.rollback()
            except Exception:
                pass
            staff = list(User.objects.filter(is_active=True).exclude(role=User.Role.DEALER).order_by("name"))

        records = {}
        try:
            qs = Attendance.objects.filter(date=day, user_id__in=[u.id for u in staff])
            if gps_schema_ready():
                qs = qs.select_related("user", "marked_by", "office")
            else:
                qs = qs.only("id", "user", "date", "check_in", "check_out", "status", "notes", "marked_by")
            for r in qs:
                records[r.user_id] = r
        except Exception:
            try:
                connection.rollback()
            except Exception:
                pass
            try:
                with connection.cursor() as c:
                    c.execute(
                        "SELECT id, user_id, check_in, check_out, status FROM attendance_attendance WHERE date = %s",
                        [day],
                    )
                    for rec_id, user_id, cin, cout, st in c.fetchall():
                        records[user_id] = SimpleNamespace(
                            id=rec_id,
                            user_id=user_id,
                            check_in=cin,
                            check_out=cout,
                            midday_at=None,
                            status=st or "unmarked",
                            notes="",
                            working_minutes=0,
                            is_late=False,
                            late_minutes=0,
                            early_checkout_minutes=0,
                            missing_events="",
                            marked_by=None,
                            office=None,
                        )
            except Exception:
                try:
                    connection.rollback()
                except Exception:
                    pass

        by_user = {}
        if gps_schema_ready():
            try:
                for e in AttendanceEvent.objects.filter(date=day, user_id__in=[u.id for u in staff]).select_related("user", "office"):
                    by_user.setdefault(e.user_id, {})[e.event_type] = e
            except Exception:
                try:
                    connection.rollback()
                except Exception:
                    pass

        rows = []
        settings_obj = AttendanceSettings.load()
        for u in staff:
            rec = records.get(u.id)
            ev = by_user.get(u.id, {})
            cin = ev.get("check_in")
            mid = ev.get("midday")
            cout = ev.get("check_out")
            status = getattr(rec, "status", None) or "unmarked"
            if status_f and status != status_f:
                continue
            dept = ""
            try:
                dept = u.hr_profile.department.name if getattr(u, "hr_profile", None) and u.hr_profile.department else ""
            except Exception:
                dept = ""
            check_in = _clock(getattr(rec, "check_in", None)) or _event_clock(cin)
            check_out = _clock(getattr(rec, "check_out", None)) or _event_clock(cout)
            midday_at = _clock(getattr(rec, "midday_at", None)) or _event_clock(mid)
            mins, hour_status = _working_status(check_in, check_out)
            if rec and not getattr(rec, "working_minutes", None) and mins:
                rec.working_minutes = mins
                if hour_status == "half_day" and status == "present":
                    status = "half_day"
            try:
                process = attendance_process(rec, settings_obj) if rec else attendance_process(None, settings_obj)
            except Exception:
                process = {
                    "day_type": "half_day" if status == "half_day" else ("full_day" if check_in and check_out else ("in_progress" if check_in else "unmarked")),
                    "label": status.replace("_", " "),
                    "working_label": f"{(mins or 0) // 60}h {(mins or 0) % 60:02d}m" if mins else "—",
                    "flags": [],
                }
            gps_bits = [getattr(e, "gps_status", "") for e in ev.values()]
            gps_status = "ok" if gps_bits and all(g == "ok" for g in gps_bits) else (gps_bits[0] if gps_bits else "")
            if any(getattr(e, "flagged", False) for e in ev.values()):
                gps_status = "suspect"
            morning = midday = evening = None
            try:
                morning = AttendanceEventSerializer(cin).data if cin else None
                midday = AttendanceEventSerializer(mid).data if mid else None
                evening = AttendanceEventSerializer(cout).data if cout else None
            except Exception:
                pass
            rows.append(
                {
                    "user": u.id,
                    "user_name": u.name,
                    "employee_id": getattr(u, "employee_id", "") or "",
                    "user_role": u.role,
                    "department": dept,
                    "mobile": getattr(u, "mobile", "") or "",
                    "date": day.isoformat(),
                    "id": getattr(rec, "id", None),
                    "check_in": check_in,
                    "midday_at": midday_at,
                    "check_out": check_out,
                    "morning_event": morning,
                    "midday_event": midday,
                    "evening_event": evening,
                    "working_minutes": getattr(rec, "working_minutes", None) or mins or 0,
                    "is_late": bool(getattr(rec, "is_late", False)),
                    "late_minutes": getattr(rec, "late_minutes", 0) or 0,
                    "missing_events": getattr(rec, "missing_events", "") or "",
                    "gps_status": gps_status,
                    "status": status,
                    "process": process,
                    "early_checkout_minutes": getattr(rec, "early_checkout_minutes", 0) or 0,
                    "notes": getattr(rec, "notes", "") or "",
                    "marked_by_name": getattr(getattr(rec, "marked_by", None), "name", "") if rec else "",
                    "office_name": getattr(getattr(rec, "office", None), "name", "") if rec else "",
                }
            )
        counts = {
            "present": 0,
            "absent": 0,
            "leave": 0,
            "half_day": 0,
            "unmarked": 0,
            "holiday": 0,
            "weekly_off": 0,
            "late": 0,
            "missing": 0,
            "outside": 0,
            "full_day": 0,
            "in_progress": 0,
            "early": 0,
            "total": len(rows),
            "outside_attempts": 0,
        }
        for row in rows:
            key = row["status"] if row["status"] in counts else "unmarked"
            counts[key] += 1
            day_type = (row.get("process") or {}).get("day_type")
            if day_type == "full_day":
                counts["full_day"] += 1
            if day_type == "in_progress":
                counts["in_progress"] += 1
            if row.get("is_late"):
                counts["late"] += 1
            if row.get("early_checkout_minutes"):
                counts["early"] += 1
        return Response({"date": day.isoformat(), "counts": counts, "rows": rows})

    @action(detail=False, methods=["post"], permission_classes=[CanConfigureAttendance])
    def mark(self, request):
        user_id = request.data.get("user")
        raw_date = request.data.get("date") or _today().isoformat()
        status_val = request.data.get("status") or Attendance.Status.PRESENT
        notes = request.data.get("notes") or ""
        if status_val not in Attendance.Status.values:
            return Response({"detail": "Invalid status."}, status=400)
        try:
            day = datetime.strptime(raw_date, "%Y-%m-%d").date()
        except ValueError:
            return Response({"detail": "Invalid date."}, status=400)
        try:
            staff = User.objects.get(pk=user_id, is_active=True)
        except User.DoesNotExist:
            return Response({"detail": "User not found."}, status=400)
        rec, _ = Attendance.objects.update_or_create(
            user=staff,
            date=day,
            defaults={
                "status": status_val,
                "notes": notes,
                "marked_by": request.user,
            },
        )
        if status_val == Attendance.Status.PRESENT and not rec.check_in:
            rec.check_in = _now_time()
            rec.save(update_fields=["check_in", "updated_at"])
        log_activity(
            request.user,
            "update",
            "Attendance",
            rec.id,
            f"Marked {staff.name} {status_val} on {day}",
        )
        return Response(AttendanceSerializer(rec).data)

    @action(detail=False, methods=["get"])
    def summary(self, request):
        now = _now()
        year = int(request.query_params.get("year") or now.year)
        month = int(request.query_params.get("month") or now.month)
        qs = Attendance.objects.filter(date__year=year, date__month=month)
        if not can_review_attendance(request.user):
            qs = qs.filter(user=request.user)
            staff = User.objects.filter(pk=request.user.pk)
        else:
            user_id = request.query_params.get("user")
            if user_id:
                qs = qs.filter(user_id=user_id)
            staff = staff_queryset(request.user)
        data = []
        for u in staff:
            uqs = qs.filter(user=u)
            data.append(
                {
                    "user": u.id,
                    "name": u.name,
                    "employee_id": u.employee_id,
                    "present": uqs.filter(status=Attendance.Status.PRESENT).count(),
                    "absent": uqs.filter(status=Attendance.Status.ABSENT).count(),
                    "leave": uqs.filter(status=Attendance.Status.LEAVE).count(),
                    "half_day": uqs.filter(status=Attendance.Status.HALF_DAY).count(),
                    "late": uqs.filter(is_late=True).count(),
                }
            )
        return Response({"year": year, "month": month, "rows": data})

    @action(detail=False, methods=["get"])
    def events(self, request):
        qs = AttendanceEvent.objects.select_related("user", "office")
        if not can_review_attendance(request.user):
            qs = qs.filter(user=request.user)
        else:
            qs = qs.filter(user__in=staff_queryset(request.user))
        date = request.query_params.get("date")
        user_id = request.query_params.get("user")
        event_type = request.query_params.get("event_type")
        if date:
            qs = qs.filter(date=date)
        if user_id:
            if not can_review_attendance(request.user) and str(user_id) != str(request.user.id):
                raise PermissionDenied("Not allowed.")
            qs = qs.filter(user_id=user_id)
        if event_type:
            qs = qs.filter(event_type=event_type)
        return Response(AttendanceEventSerializer(qs[:500], many=True).data)

    @action(detail=False, methods=["get"], permission_classes=[CanReviewAttendance])
    def trend(self, request):
        raw = request.query_params.get("date") or today_date().isoformat()
        try:
            end = datetime.strptime(str(raw)[:10], "%Y-%m-%d").date()
        except ValueError:
            end = today_date()
        start = end - timedelta(days=6)
        staff_ids = list(staff_queryset(request.user).values_list("id", flat=True))
        total = len(staff_ids)
        marked = {start + timedelta(days=i): 0 for i in range(7)}
        if staff_ids:
            rows = Attendance.objects.filter(date__gte=start, date__lte=end, user_id__in=staff_ids).only(
                "user_id", "date", "status", "check_in", "check_out"
            )
            seen = set()
            for rec in rows:
                key = (rec.user_id, rec.date)
                if key in seen:
                    continue
                seen.add(key)
                status = rec.status or ""
                if status in ("leave", "absent"):
                    continue
                if rec.check_in or status in ("present", "half_day"):
                    marked[rec.date] = marked.get(rec.date, 0) + 1
        points = []
        for i in range(7):
            day = start + timedelta(days=i)
            count = marked.get(day, 0)
            points.append(
                {
                    "date": day.isoformat(),
                    "label": day.strftime("%d %b").lstrip("0"),
                    "pct": round((count / total) * 100) if total else 0,
                }
            )
        return Response({"rows": points})

    @action(detail=False, methods=["get"])
    def history(self, request):
        try:
            connection.rollback()
        except Exception:
            pass
        close_forgotten_checkouts()
        date_from = request.query_params.get("from") or request.query_params.get("date_from")
        if not date_from:
            date_from = (_today() - timedelta(days=90)).isoformat()
        date_to = request.query_params.get("to") or request.query_params.get("date_to")
        user_id = request.query_params.get("user")
        try:
            qs = self.get_queryset().filter(date__gte=date_from)
            if date_to:
                qs = qs.filter(date__lte=date_to)
            if user_id and can_review_attendance(request.user):
                qs = qs.filter(user_id=user_id)
            data = AttendanceSerializer(qs.order_by("-date")[:200], many=True).data
            events = []
            if gps_schema_ready():
                event_qs = AttendanceEvent.objects.filter(date__gte=date_from).select_related("user", "office")
                if not can_review_attendance(request.user):
                    event_qs = event_qs.filter(user=request.user)
                elif user_id:
                    event_qs = event_qs.filter(user_id=user_id)
                else:
                    event_qs = event_qs.filter(user__in=staff_queryset(request.user))
                if date_to:
                    event_qs = event_qs.filter(date__lte=date_to)
                events = AttendanceEventSerializer(event_qs.order_by("-date", "event_type")[:400], many=True).data
            return Response({"rows": data, "events": events})
        except Exception:
            att = Attendance._meta.db_table
            usr = User._meta.db_table
            sql = f"""
                SELECT a.id, a.user_id, u.name, u.employee_id, a.date, a.check_in, a.check_out, a.status
                FROM {att} a
                JOIN {usr} u ON u.id = a.user_id
                WHERE a.date >= %s
            """
            params: list = [date_from]
            if date_to:
                sql += " AND a.date <= %s"
                params.append(date_to)
            if not can_review_attendance(request.user):
                sql += " AND a.user_id = %s"
                params.append(request.user.pk)
            elif user_id:
                sql += " AND a.user_id = %s"
                params.append(user_id)
            sql += " ORDER BY a.date DESC LIMIT 200"
            rows = []
            with connection.cursor() as c:
                c.execute(sql, params)
                for rec in c.fetchall():
                    cin, cout = rec[5], rec[6]
                    minutes = 0
                    if cin and cout:
                        t0 = datetime.combine(_today(), cin) if hasattr(cin, "hour") else None
                        t1 = datetime.combine(_today(), cout) if hasattr(cout, "hour") else None
                        if t0 and t1:
                            if t1 < t0:
                                t1 += timedelta(days=1)
                            minutes = int((t1 - t0).total_seconds() // 60)
                    hours = minutes / 60.0
                    status = rec[7] or "present"
                    if status not in ("leave", "absent", "holiday", "weekly_off"):
                        if cin and cout and hours and hours < 4:
                            day_type, label = "half_day", "Half day"
                        elif cin and cout:
                            day_type, label = "full_day", "Full day"
                        elif cin:
                            day_type, label = "in_progress", "In progress"
                        else:
                            day_type, label = "unmarked", "Not marked"
                    else:
                        day_type, label = status, status.replace("_", " ").title()
                    rows.append(
                        {
                            "id": rec[0],
                            "user": rec[1],
                            "user_name": rec[2],
                            "employee_id": rec[3],
                            "date": rec[4].isoformat() if hasattr(rec[4], "isoformat") else str(rec[4]),
                            "check_in": rec[5].strftime("%H:%M:%S") if rec[5] and hasattr(rec[5], "strftime") else rec[5],
                            "check_out": rec[6].strftime("%H:%M:%S") if rec[6] and hasattr(rec[6], "strftime") else rec[6],
                            "status": status,
                            "working_minutes": minutes,
                            "process": {
                                "day_type": day_type,
                                "label": label,
                                "status": status,
                                "check_in": str(rec[5])[:5] if rec[5] else None,
                                "check_out": str(rec[6])[:5] if rec[6] else None,
                                "working_minutes": minutes,
                                "working_label": f"{minutes // 60}h {minutes % 60:02d}m" if minutes else "—",
                                "flags": [],
                            },
                        }
                    )
            return Response({"rows": rows, "events": []})

    @action(detail=False, methods=["get", "put", "patch"], url_path="settings", permission_classes=[IsAuthenticated])
    def attendance_settings(self, request):
        try:
            obj = AttendanceSettings.load()
        except Exception:
            if request.method == "GET":
                return Response(
                    {
                        "morning_time": "09:00:00",
                        "midday_time": "13:00:00",
                        "evening_time": "17:00:00",
                        "grace_minutes": 15,
                        "early_checkout_grace_minutes": 15,
                        "half_day_hours": "4.00",
                        "require_gps": True,
                        "max_accuracy_m": 100,
                        "allow_correction_requests": True,
                        "morning_open": "06:00:00",
                        "morning_close": "23:59:00",
                        "midday_open": "11:00:00",
                        "midday_close": "16:00:00",
                        "evening_open": "16:00:00",
                        "evening_close": "23:59:00",
                        "geocoding_provider": "auto",
                    }
                )
            return Response(
                {"detail": "Attendance settings table is missing. Redeploy backend so migrate can run."},
                status=400,
            )
        if request.method == "GET":
            return Response(AttendanceSettingsSerializer(obj).data)
        if not can_configure_attendance(request.user):
            raise PermissionDenied("Only Admin or HR can change attendance settings.")
        ser = AttendanceSettingsSerializer(obj, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response(ser.data)

    @action(detail=False, methods=["get"], permission_classes=[CanReviewAttendance])
    def attempts(self, request):
        qs = AttendancePunchAttempt.objects.select_related("user")
        date = request.query_params.get("date")
        if date:
            qs = qs.filter(date=date)
        return Response(AttendancePunchAttemptSerializer(qs[:300], many=True).data)

    @action(detail=False, methods=["get"], permission_classes=[CanReviewAttendance])
    def export(self, request):
        kind = request.query_params.get("kind") or "daily"
        raw = request.query_params.get("date") or _today().isoformat()
        try:
            day = datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            day = _today()
        staff = staff_queryset(request.user)
        buffer = StringIO()
        writer = csv.writer(buffer)
        if kind == "monthly":
            year = int(request.query_params.get("year") or day.year)
            month = int(request.query_params.get("month") or day.month)
            writer.writerow(["Employee ID", "Name", "Present", "Absent", "Leave", "Half day", "Late"])
            qs = Attendance.objects.filter(date__year=year, date__month=month)
            for u in staff:
                uqs = qs.filter(user=u)
                writer.writerow(
                    [
                        u.employee_id,
                        u.name,
                        uqs.filter(status="present").count(),
                        uqs.filter(status="absent").count(),
                        uqs.filter(status="leave").count(),
                        uqs.filter(status="half_day").count(),
                        uqs.filter(is_late=True).count(),
                    ]
                )
            filename = f"attendance-monthly-{year}-{month:02d}.csv"
        elif kind == "late":
            writer.writerow(["Date", "Employee ID", "Name", "Check-in", "Late minutes"])
            qs = Attendance.objects.filter(date=day, is_late=True, user__in=staff).select_related("user")
            for r in qs:
                writer.writerow([r.date, r.user.employee_id, r.user.name, r.check_in, r.late_minutes])
            filename = f"attendance-late-{day}.csv"
        elif kind == "missing":
            writer.writerow(["Date", "Employee ID", "Name", "Missing events"])
            qs = Attendance.objects.filter(date=day, user__in=staff).exclude(missing_events="").select_related("user")
            for r in qs:
                writer.writerow([r.date, r.user.employee_id, r.user.name, r.missing_events])
            filename = f"attendance-missing-{day}.csv"
        elif kind == "gps":
            writer.writerow(
                ["Date", "Employee", "Event", "Time", "Lat", "Lng", "Address", "Distance m", "GPS", "Flagged"]
            )
            qs = AttendanceEvent.objects.filter(date=day, user__in=staff).select_related("user")
            for e in qs:
                writer.writerow(
                    [
                        e.date,
                        e.user.name,
                        e.event_type,
                        timezone.localtime(e.marked_at).strftime("%H:%M:%S"),
                        e.latitude,
                        e.longitude,
                        e.address,
                        e.distance_m,
                        e.gps_status,
                        e.flagged,
                    ]
                )
            filename = f"attendance-gps-{day}.csv"
        elif kind == "hours":
            writer.writerow(["Date", "Employee ID", "Name", "Check-in", "Check-out", "Working minutes"])
            qs = Attendance.objects.filter(date=day, user__in=staff).select_related("user")
            for r in qs:
                writer.writerow(
                    [r.date, r.user.employee_id, r.user.name, r.check_in, r.check_out, r.working_minutes]
                )
            filename = f"attendance-hours-{day}.csv"
        else:
            writer.writerow(
                [
                    "Employee ID",
                    "Name",
                    "Role",
                    "Status",
                    "Check-in",
                    "Midday",
                    "Check-out",
                    "Working minutes",
                    "Late",
                    "Missing",
                ]
            )
            recs = {r.user_id: r for r in Attendance.objects.filter(date=day, user__in=staff)}
            for u in staff:
                r = recs.get(u.id)
                writer.writerow(
                    [
                        u.employee_id,
                        u.name,
                        u.role,
                        r.status if r else "unmarked",
                        r.check_in if r else "",
                        r.midday_at if r else "",
                        r.check_out if r else "",
                        r.working_minutes if r else 0,
                        r.is_late if r else "",
                        r.missing_events if r else "check_in,midday,check_out",
                    ]
                )
            filename = f"attendance-daily-{day}.csv"
        resp = HttpResponse(buffer.getvalue(), content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp


class OfficeLocationViewSet(viewsets.ModelViewSet):
    serializer_class = OfficeLocationSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = OfficeLocation.objects.all()
        if not can_configure_attendance(self.request.user):
            return qs.filter(is_active=True)
        return qs

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated()]
        return [CanConfigureAttendance()]

    def perform_destroy(self, instance):
        instance.is_active = False
        instance.save(update_fields=["is_active", "updated_at"])


class AttendanceCorrectionViewSet(viewsets.ModelViewSet):
    serializer_class = AttendanceCorrectionSerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = AttendanceCorrection.objects.select_related("user", "reviewed_by")
        user = self.request.user
        if can_review_attendance(user):
            if user.role == User.Role.MANAGER and not user.is_admin:
                return qs.filter(user__in=staff_queryset(user))
            return qs
        return qs.filter(user=user)

    def perform_create(self, serializer):
        settings = AttendanceSettings.load()
        if not settings.allow_correction_requests:
            raise ValidationError({"detail": "Correction requests are disabled."})
        rec = serializer.save(user=self.request.user)
        from enterprise.models import Notification

        for admin in User.objects.filter(is_active=True, role__in=[User.Role.ADMIN, User.Role.HR]):
            notify(
                admin,
                Notification.Kind.SYSTEM,
                "Pending attendance correction",
                f"{self.request.user.name} requested {rec.event_type} correction for {rec.date}.",
                link="/attendance",
            )

    @action(detail=True, methods=["post"], permission_classes=[CanReviewAttendance])
    def review(self, request, pk=None):
        item = self.get_object()
        if request.user.role == User.Role.MANAGER and item.user.manager_id != request.user.id and not request.user.is_admin:
            raise PermissionDenied("You can only review your team.")
        approve = str(request.data.get("decision") or request.data.get("action") or "").lower() in (
            "approve",
            "approved",
            "yes",
        )
        apply_correction(item, request.user, approve, request.data.get("remarks") or "")
        item.refresh_from_db()
        return Response(AttendanceCorrectionSerializer(item).data)


def _as_time_str(value):
    raw = str(value or "").strip()
    if len(raw) >= 8 and raw[2] == ":":
        return raw[:8]
    if len(raw) >= 5:
        return raw[:5] + ":00"
    return raw


@api_view(["GET", "PUT", "PATCH"])
@permission_classes([IsAuthenticated])
def attendance_rules(request):
    """Stable settings URL that does not clash with /attendance/<pk>/."""
    defaults = {
        "morning_time": "09:00:00",
        "midday_time": "13:00:00",
        "evening_time": "17:00:00",
        "grace_minutes": 15,
        "early_checkout_grace_minutes": 15,
        "half_day_hours": "4.00",
        "require_gps": False,
        "max_accuracy_m": 100,
        "allow_correction_requests": True,
        "morning_open": "06:00:00",
        "morning_close": "23:59:00",
        "midday_open": "11:00:00",
        "midday_close": "16:00:00",
        "evening_open": "16:00:00",
        "evening_close": "23:59:00",
        "geocoding_provider": "auto",
    }
    try:
        obj = AttendanceSettings.load()
    except Exception:
        return Response(defaults if request.method == "GET" else {**defaults, **dict(request.data)})

    if request.method == "GET":
        return Response(AttendanceSettingsSerializer(obj).data)

    if not can_configure_attendance(request.user):
        raise PermissionDenied("Only Admin or HR can change attendance settings.")

    data = dict(request.data)
    for key in (
        "morning_time",
        "midday_time",
        "evening_time",
        "morning_open",
        "morning_close",
        "midday_open",
        "midday_close",
        "evening_open",
        "evening_close",
    ):
        if key in data:
            data[key] = _as_time_str(data[key])
    ser = AttendanceSettingsSerializer(obj, data=data, partial=True)
    if not ser.is_valid():
        return Response(ser.errors, status=400)
    ser.save()
    return Response(ser.data)
