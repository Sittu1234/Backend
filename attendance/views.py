import csv
from datetime import datetime, timedelta
from io import StringIO

from django.db import DatabaseError, connection, transaction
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
from .services import (
    apply_correction,
    attendance_process,
    can_configure_attendance,
    can_review_attendance,
    gps_schema_ready,
    legacy_punch,
    mark_attendance_event,
    now_local,
    refresh_day,
    staff_queryset,
    today as today_date,
)


def _now():
    return timezone.localtime()


def _today():
    return _now().date()


def _now_time():
    return _now().time().replace(microsecond=0)


def _gps_payload(request):
    data = request.data if hasattr(request, "data") else {}
    return {
        "latitude": data.get("latitude"),
        "longitude": data.get("longitude"),
        "accuracy": data.get("accuracy") if data.get("accuracy") is not None else data.get("accuracy_m"),
        "client_timestamp": data.get("client_timestamp"),
    }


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
        return [IsAuthenticated()]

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

        # GPS must never abort the DB transaction used for the real punch.
        try:
            connection.rollback()
        except Exception:
            pass

        saved = None
        if event_type in (AttendanceEvent.EventType.CHECK_IN, AttendanceEvent.EventType.CHECK_OUT, "check_in", "check_out"):
            try:
                saved = legacy_punch(request.user, event_type)
            except ValidationError as exc:
                return Response({"detail": _err(exc)}, status=400)
            except Exception as exc:
                try:
                    connection.rollback()
                except Exception:
                    pass
                return Response({"detail": f"Could not save attendance ({exc.__class__.__name__})."}, status=400)

        try:
            if gps_schema_ready():
                with transaction.atomic():
                    rec, event = mark_attendance_event(request, event_type, **_gps_payload(request))
                try:
                    log_activity(request.user, event_type, "Attendance", rec.id, f"{event_type} {rec.date}")
                    return Response(
                        {
                            "attendance": AttendanceSerializer(rec).data,
                            "event": AttendanceEventSerializer(event).data,
                            **(saved or {}),
                        }
                    )
                except Exception:
                    return Response(saved or {"status": rec.status, "id": rec.id})
        except ValidationError as exc:
            if saved:
                return Response(saved)
            return Response({"detail": _err(exc)}, status=400)
        except Exception:
            try:
                connection.rollback()
            except Exception:
                pass
            if saved:
                return Response(saved)

        if saved:
            return Response(saved)
        return Response({"detail": "Attendance could not be recorded."}, status=400)

    @action(detail=False, methods=["post"])
    def check_in(self, request):
        return self._event_or_error(request, AttendanceEvent.EventType.CHECK_IN)

    @action(detail=False, methods=["post"])
    def check_out(self, request):
        return self._event_or_error(request, AttendanceEvent.EventType.CHECK_OUT)

    @action(detail=False, methods=["post"])
    def midday(self, request):
        return self._event_or_error(request, AttendanceEvent.EventType.MIDDAY)

    @action(detail=False, methods=["post"])
    def mark_event(self, request):
        event_type = request.data.get("event_type") or request.data.get("event")
        return self._event_or_error(request, event_type)

    @action(detail=False, methods=["get"])
    def today(self, request):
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

    @action(detail=False, methods=["get"], permission_classes=[CanReviewAttendance])
    def roster(self, request):
        raw = request.query_params.get("date") or _today().isoformat()
        try:
            day = datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            day = _today()
        staff = staff_queryset(request.user).order_by("name")
        try:
            staff = staff.select_related("hr_profile__department")
        except Exception:
            pass
        department = request.query_params.get("department")
        role = request.query_params.get("role")
        status_f = request.query_params.get("status")
        office_id = request.query_params.get("office")
        employee = request.query_params.get("employee")
        if department:
            staff = staff.filter(hr_profile__department_id=department)
        if role:
            staff = staff.filter(role=role)
        if employee:
            staff = staff.filter(pk=employee)
        records = {
            r.user_id: r
            for r in Attendance.objects.filter(date=day, user__in=staff).select_related("user", "marked_by", "office")
        }
        events = AttendanceEvent.objects.filter(date=day, user__in=staff)
        by_user = {}
        for e in events:
            by_user.setdefault(e.user_id, {})[e.event_type] = e
        rows = []
        for u in staff:
            rec = records.get(u.id)
            ev = by_user.get(u.id, {})
            cin = ev.get(AttendanceEvent.EventType.CHECK_IN)
            mid = ev.get(AttendanceEvent.EventType.MIDDAY)
            cout = ev.get(AttendanceEvent.EventType.CHECK_OUT)
            status = rec.status if rec else "unmarked"
            if office_id and rec and str(rec.office_id) != str(office_id):
                continue
            if status_f and status != status_f:
                continue
            dept = ""
            try:
                dept = u.hr_profile.department.name if u.hr_profile and u.hr_profile.department else ""
            except Exception:
                dept = ""
            gps_bits = [e.gps_status for e in ev.values()]
            gps_status = "ok" if gps_bits and all(g == "ok" for g in gps_bits) else (gps_bits[0] if gps_bits else "")
            if any(getattr(e, "flagged", False) for e in ev.values()):
                gps_status = "suspect"
            rows.append(
                {
                    "user": u.id,
                    "user_name": u.name,
                    "employee_id": u.employee_id,
                    "user_role": u.role,
                    "department": dept,
                    "mobile": u.mobile,
                    "date": day.isoformat(),
                    "id": rec.id if rec else None,
                    "check_in": rec.check_in.strftime("%H:%M:%S") if rec and rec.check_in else None,
                    "midday_at": rec.midday_at.strftime("%H:%M:%S") if rec and getattr(rec, "midday_at", None) else None,
                    "check_out": rec.check_out.strftime("%H:%M:%S") if rec and rec.check_out else None,
                    "morning_event": AttendanceEventSerializer(cin).data if cin else None,
                    "midday_event": AttendanceEventSerializer(mid).data if mid else None,
                    "evening_event": AttendanceEventSerializer(cout).data if cout else None,
                    "working_minutes": rec.working_minutes if rec else 0,
                    "is_late": rec.is_late if rec else False,
                    "late_minutes": rec.late_minutes if rec else 0,
                    "missing_events": rec.missing_events if rec else "check_in,midday,check_out",
                    "gps_status": gps_status,
                    "status": status,
                    "process": attendance_process(rec) if rec else attendance_process(None),
                    "early_checkout_minutes": rec.early_checkout_minutes if rec else 0,
                    "notes": rec.notes if rec else "",
                    "marked_by_name": rec.marked_by.name if rec and rec.marked_by else "",
                    "office_name": rec.office.name if rec and rec.office else "",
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
            if row.get("missing_events"):
                counts["missing"] += 1
            for evk in ("morning_event", "midday_event", "evening_event"):
                ev = row.get(evk)
                if ev and ev.get("gps_status") == "outside":
                    counts["outside"] += 1
                    break
        attempts = AttendancePunchAttempt.objects.filter(date=day, reason="geofence").count()
        counts["outside_attempts"] = attempts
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

    @action(detail=False, methods=["get"])
    def history(self, request):
        try:
            connection.rollback()
        except Exception:
            pass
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
                event_qs = AttendanceEvent.objects.filter(date__gte=date_from)
                if not can_review_attendance(request.user):
                    event_qs = event_qs.filter(user=request.user)
                elif user_id:
                    event_qs = event_qs.filter(user_id=user_id)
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

    @action(detail=False, methods=["get", "put", "patch"], permission_classes=[IsAuthenticated])
    def settings(self, request):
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
