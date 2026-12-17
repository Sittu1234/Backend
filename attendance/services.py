import threading
from datetime import datetime, time as dtime, timedelta

from django.db import connection, transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from accounts.models import User
from enterprise.notify import notify

from .geo import haversine_m, reverse_geocode, round_coord
from .models import (
    Attendance,
    AttendanceAuditLog,
    AttendanceCorrection,
    AttendanceEvent,
    AttendancePunchAttempt,
    AttendanceSettings,
    OfficeLocation,
)


_GPS_SCHEMA = None


def gps_schema_ready():
    """False until attendance.0002 has been applied (avoids 500s on live DB)."""
    global _GPS_SCHEMA
    if _GPS_SCHEMA is None:
        try:
            _GPS_SCHEMA = "attendance_attendanceevent" in connection.introspection.table_names()
        except Exception:
            _GPS_SCHEMA = False
    return _GPS_SCHEMA


def now_local():
    return timezone.localtime()


def today():
    return now_local().date()


def can_review_attendance(user):
    return bool(
        user
        and user.is_authenticated
        and (user.is_admin or getattr(user, "is_md", False) or user.role in (User.Role.HR, User.Role.MANAGER))
    )


def can_configure_attendance(user):
    return bool(user and user.is_authenticated and (user.is_admin or user.role == User.Role.HR))


def staff_queryset(viewer):
    qs = User.objects.filter(is_active=True).exclude(role=User.Role.DEALER)
    if viewer.is_admin or viewer.role == User.Role.HR:
        return qs
    if getattr(viewer, "is_md", False):
        return qs.exclude(role=User.Role.ADMIN)
    if viewer.role == User.Role.MANAGER:
        return qs.filter(manager=viewer)
    return qs.filter(pk=viewer.pk)


def _time_in_window(t, open_t, close_t):
    if open_t <= close_t:
        return open_t <= t <= close_t
    return t >= open_t or t <= close_t


def window_for(event_type, settings: AttendanceSettings):
    if event_type == AttendanceEvent.EventType.CHECK_IN:
        return settings.morning_open, settings.morning_close
    if event_type == AttendanceEvent.EventType.MIDDAY:
        return settings.midday_open, settings.midday_close
    return settings.evening_open, settings.evening_close


def nearest_office(lat, lng):
    offices = list(OfficeLocation.objects.filter(is_active=True))
    if not offices or lat is None or lng is None:
        return None, None
    best, best_d = None, None
    for office in offices:
        d = haversine_m(lat, lng, office.latitude, office.longitude)
        if best_d is None or d < best_d:
            best, best_d = office, d
    return best, best_d


def _record_attempt(user, day, event_type, lat, lng, acc, dist, reason, detail):
    AttendancePunchAttempt.objects.create(
        user=user,
        date=day,
        event_type=event_type,
        latitude=lat,
        longitude=lng,
        accuracy_m=acc,
        distance_m=dist,
        reason=reason,
        detail=detail[:255],
    )


def _notify_admins(kind_title, body, link="/attendance"):
    from enterprise.models import Notification

    for admin in User.objects.filter(is_active=True, role=User.Role.ADMIN):
        notify(admin, Notification.Kind.SYSTEM, kind_title, body, link=link)


def _bind(value):
    """SQLite on Python 3.12+ does not accept time/datetime objects in raw SQL."""
    if connection.vendor != "sqlite" or value is None:
        return value
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if hasattr(value, "hour") and hasattr(value, "strftime"):
        return value.strftime("%H:%M:%S")
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _fmt_time(value):
    if not value:
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%H:%M:%S")
    return str(value)[:8]


def _as_clock(value):
    if not value:
        return None
    if hasattr(value, "hour"):
        return value
    raw = str(value)
    if len(raw) >= 8 and raw[2] == ":":
        return datetime.strptime(raw[:8], "%H:%M:%S").time()
    if len(raw) >= 5:
        return datetime.strptime(raw[:5], "%H:%M").time()
    return None


def _working_status(check_in, check_out, half_day_hours=4):
    cin = _as_clock(check_in)
    cout = _as_clock(check_out)
    if not cin or not cout:
        return None, None
    start = datetime.combine(today(), cin)
    end = datetime.combine(today(), cout)
    if end < start:
        end += timedelta(days=1)
    mins = int((end - start).total_seconds() // 60)
    status = "half_day" if (mins / 60.0) < float(half_day_hours) else "present"
    return mins, status


AUTO_CHECKOUT = dtime(19, 0, 0)
AUTO_CHECKOUT_NOTE = "Auto check-out at 7:00 PM"
_AUTO_CHECKOUT_STARTED = False


def close_forgotten_checkouts(now=None):
    """Check out open punches at 7:00 PM Asia/Kolkata when the employee did not.

    A punch is closed only when check-in is before 7:00 PM and check-out is still empty.
    Today waits until 7:00 PM. Earlier dates are closed on the next run.
    """
    now = timezone.localtime(now or now_local())
    today_d = now.date()
    clock = now.time().replace(microsecond=0)
    include_today = clock >= AUTO_CHECKOUT
    try:
        with connection.cursor() as c:
            date_sql = "date <= %s" if include_today else "date < %s"
            c.execute(
                "SELECT id, check_in, notes FROM attendance_attendance "
                "WHERE check_in IS NOT NULL AND check_out IS NULL AND "
                + date_sql
                + " AND (status IS NULL OR status IN ('present', 'half_day', ''))",
                [_bind(today_d)],
            )
            rows = c.fetchall()
            closed = 0
            for rec_id, cin, notes in rows:
                cin_t = _as_clock(cin)
                if not cin_t or cin_t >= AUTO_CHECKOUT:
                    continue
                mins, status = _working_status(cin_t, AUTO_CHECKOUT)
                note = str(notes or "").strip()
                if AUTO_CHECKOUT_NOTE not in note:
                    note = f"{note} {AUTO_CHECKOUT_NOTE}".strip()[:255]
                c.execute(
                    "UPDATE attendance_attendance SET check_out = %s, status = %s, "
                    "working_minutes = %s, notes = %s, updated_at = %s "
                    "WHERE id = %s AND check_out IS NULL",
                    [_bind(AUTO_CHECKOUT), status or "present", mins or 0, note, _bind(now), rec_id],
                )
                closed += c.rowcount or 0
        return closed
    except Exception:
        try:
            connection.rollback()
        except Exception:
            pass
        return 0


def start_auto_checkout_loop():
    """Close forgotten punches within a minute of 7:00 PM while the API is running."""
    global _AUTO_CHECKOUT_STARTED
    if _AUTO_CHECKOUT_STARTED:
        return
    _AUTO_CHECKOUT_STARTED = True

    def loop():
        import time

        from django.db import close_old_connections

        while True:
            try:
                close_old_connections()
                close_forgotten_checkouts()
            except Exception:
                try:
                    connection.close()
                except Exception:
                    pass
            time.sleep(60)

    threading.Thread(target=loop, name="auto-checkout", daemon=True).start()


def record_punch(user, event_type):
    """Single write to attendance_attendance (check-in / check-out / midday)."""
    close_forgotten_checkouts()
    if not user or not getattr(user, "is_authenticated", False) or not getattr(user, "is_internal", False):
        raise ValidationError({"detail": "Only internal employees can mark attendance."})
    event_type = str(event_type or "").strip()
    now = now_local()
    day = now.date()
    clock = now.time().replace(microsecond=0)
    ts = now
    with connection.cursor() as c:
        c.execute(
            "SELECT id, check_in, check_out, status FROM attendance_attendance WHERE user_id = %s AND date = %s",
            [user.pk, _bind(day)],
        )
        row = c.fetchone()
        if event_type == "check_in":
            if row and row[1]:
                raise ValidationError({"detail": "Already checked in today."})
            if row:
                c.execute(
                    "UPDATE attendance_attendance SET check_in = %s, status = %s, marked_by_id = %s, updated_at = %s WHERE id = %s",
                    [_bind(clock), "present", user.pk, _bind(ts), row[0]],
                )
                rec_id = row[0]
            else:
                punch_cols = (
                    "user_id, date, check_in, status, notes, marked_by_id, "
                    "late_minutes, early_checkout_minutes, working_minutes, is_late, missing_events, "
                    "created_at, updated_at"
                )
                punch_vals = [_bind(v) for v in (user.pk, day, clock, "present", "", user.pk, 0, 0, 0, False, "", ts, ts)]
                if connection.vendor == "postgresql":
                    c.execute(
                        f"INSERT INTO attendance_attendance ({punch_cols}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                        punch_vals,
                    )
                    rec_id = c.fetchone()[0]
                else:
                    c.execute(
                        f"INSERT INTO attendance_attendance ({punch_cols}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        punch_vals,
                    )
                    rec_id = c.lastrowid
            return {
                "id": rec_id,
                "user": user.pk,
                "date": day.isoformat(),
                "check_in": clock.strftime("%H:%M:%S"),
                "check_out": _fmt_time(row[2]) if row else None,
                "midday_at": None,
                "status": "present",
                "process": {"day_type": "in_progress", "label": "In progress", "working_label": "—", "flags": []},
            }
        if event_type == "check_out":
            if not row or not row[1]:
                raise ValidationError({"detail": "Check in first."})
            if row[2]:
                raise ValidationError({"detail": "Already checked out today."})
            mins, status = _working_status(row[1], clock)
            status = status or (row[3] or "present")
            c.execute(
                "UPDATE attendance_attendance SET check_out = %s, status = %s, working_minutes = %s, updated_at = %s WHERE id = %s",
                [_bind(clock), status, mins or 0, _bind(ts), row[0]],
            )
            hours = (mins or 0) / 60.0
            day_type = "half_day" if status == "half_day" else "full_day"
            return {
                "id": row[0],
                "user": user.pk,
                "date": day.isoformat(),
                "check_in": _fmt_time(row[1]),
                "check_out": clock.strftime("%H:%M:%S"),
                "status": status,
                "working_minutes": mins or 0,
                "process": {
                    "day_type": day_type,
                    "label": "Half day" if day_type == "half_day" else "Full day",
                    "working_label": f"{(mins or 0) // 60}h {(mins or 0) % 60:02d}m" if mins else "—",
                    "flags": [],
                },
            }
        if event_type == "midday":
            if not row or not row[1]:
                raise ValidationError({"detail": "Check in first."})
            if gps_schema_ready():
                try:
                    c.execute(
                        "UPDATE attendance_attendance SET midday_at = %s, updated_at = %s WHERE id = %s",
                        [_bind(clock), _bind(ts), row[0]],
                    )
                except Exception:
                    try:
                        connection.rollback()
                    except Exception:
                        pass
            return {
                "id": row[0],
                "user": user.pk,
                "date": day.isoformat(),
                "check_in": _fmt_time(row[1]),
                "check_out": _fmt_time(row[2]),
                "midday_at": clock.strftime("%H:%M:%S"),
                "status": row[3] or "present",
            }
        raise ValidationError({"detail": "Invalid attendance event."})


def legacy_punch(user, event_type):
    return record_punch(user, event_type)


def refresh_day(user, day, settings=None):
    settings = settings or AttendanceSettings.load()
    rec = Attendance.objects.filter(user=user, date=day).first()
    if not rec:
        return None
    if rec.status in (Attendance.Status.LEAVE, Attendance.Status.HOLIDAY, Attendance.Status.WEEKLY_OFF):
        return rec
    events = {e.event_type: e for e in AttendanceEvent.objects.filter(user=user, date=day)}
    cin = events.get(AttendanceEvent.EventType.CHECK_IN)
    mid = events.get(AttendanceEvent.EventType.MIDDAY)
    cout = events.get(AttendanceEvent.EventType.CHECK_OUT)
    rec.check_in = timezone.localtime(cin.marked_at).time().replace(microsecond=0) if cin else rec.check_in
    rec.midday_at = timezone.localtime(mid.marked_at).time().replace(microsecond=0) if mid else rec.midday_at
    rec.check_out = timezone.localtime(cout.marked_at).time().replace(microsecond=0) if cout else rec.check_out
    rec.office = (cin or mid or cout).office if (cin or mid or cout) else rec.office

    missing = []
    if not cin:
        missing.append("check_in")
    if not mid:
        missing.append("midday")
    if not cout:
        missing.append("check_out")
    rec.missing_events = ",".join(missing)

    rec.is_late = False
    rec.late_minutes = 0
    rec.early_checkout_minutes = 0
    rec.working_minutes = 0
    if cin:
        start = datetime.combine(day, settings.morning_time)
        grace = start + timedelta(minutes=settings.grace_minutes)
        actual = datetime.combine(day, rec.check_in)
        if actual > grace:
            rec.is_late = True
            rec.late_minutes = int((actual - grace).total_seconds() // 60)
    if cout and rec.check_in:
        start_dt = datetime.combine(day, rec.check_in)
        end_dt = datetime.combine(day, rec.check_out)
        if end_dt < start_dt:
            end_dt += timedelta(days=1)
        rec.working_minutes = int((end_dt - start_dt).total_seconds() // 60)
        close = datetime.combine(day, settings.evening_time)
        early_limit = close - timedelta(minutes=settings.early_checkout_grace_minutes)
        actual_out = datetime.combine(day, rec.check_out)
        if actual_out < early_limit:
            rec.early_checkout_minutes = int((early_limit - actual_out).total_seconds() // 60)

    if rec.status not in (Attendance.Status.LEAVE, Attendance.Status.HOLIDAY, Attendance.Status.WEEKLY_OFF, Attendance.Status.ABSENT):
        hours = rec.working_minutes / 60.0 if rec.working_minutes else 0
        if cin and cout and hours and hours < float(settings.half_day_hours):
            rec.status = Attendance.Status.HALF_DAY
        elif cin:
            rec.status = Attendance.Status.PRESENT
    rec.save()
    return rec


def _fmt_hm(value):
    if not value:
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%H:%M")
    return str(value)[:5]


def attendance_process(rec, settings=None):
    """Full-day / half-day / timings / late / early-out for UI and reports."""
    settings = settings or (AttendanceSettings.load() if rec is not None else None)
    scheduled = None
    if settings:
        scheduled = {
            "office_start": _fmt_hm(settings.morning_time),
            "midday": _fmt_hm(settings.midday_time),
            "office_close": _fmt_hm(settings.evening_time),
            "grace_minutes": settings.grace_minutes,
            "half_day_hours": float(settings.half_day_hours),
        }
    if rec is None:
        return {
            "day_type": "unmarked",
            "label": "Not marked",
            "status": "unmarked",
            "check_in": None,
            "midday": None,
            "check_out": None,
            "working_minutes": 0,
            "working_label": "—",
            "late_minutes": 0,
            "early_checkout_minutes": 0,
            "flags": [],
            "scheduled": scheduled,
        }
    flags = []
    if getattr(rec, "is_late", False) and rec.late_minutes:
        flags.append({"code": "late", "label": f"Late {rec.late_minutes} min"})
    if getattr(rec, "early_checkout_minutes", 0):
        flags.append({"code": "early_checkout", "label": f"Early checkout {rec.early_checkout_minutes} min"})
    missing = [m for m in (getattr(rec, "missing_events", "") or "").split(",") if m]
    if rec.check_in and "midday" in missing:
        flags.append({"code": "missing_midday", "label": "Midday pending"})
    if rec.check_in and "check_out" in missing:
        flags.append({"code": "missing_checkout", "label": "Checkout pending"})
    hours = (rec.working_minutes or 0) / 60.0
    status = rec.status
    threshold = float(settings.half_day_hours) if settings else 4
    if status in ("leave", "holiday", "weekly_off", "absent"):
        day_type = status
        label = {
            "leave": "Leave",
            "holiday": "Holiday",
            "weekly_off": "Weekly off",
            "absent": "Absent",
        }[status]
    elif status == "half_day" or (rec.check_in and rec.check_out and hours and hours < threshold):
        day_type = "half_day"
        label = "Half day"
        if rec.is_late:
            label = "Half day · Late"
    elif rec.check_in and rec.check_out and hours >= threshold:
        day_type = "full_day"
        label = "Full day · Late" if rec.is_late else "Full day"
    elif rec.check_in:
        day_type = "in_progress"
        label = "In progress"
    else:
        day_type = "unmarked"
        label = "Not marked"
    mins = rec.working_minutes or 0
    working_label = f"{mins // 60}h {mins % 60:02d}m" if mins else "—"
    return {
        "day_type": day_type,
        "label": label,
        "status": status,
        "check_in": _fmt_hm(rec.check_in),
        "midday": _fmt_hm(getattr(rec, "midday_at", None)),
        "check_out": _fmt_hm(rec.check_out),
        "working_minutes": mins,
        "working_label": working_label,
        "late_minutes": rec.late_minutes or 0,
        "early_checkout_minutes": rec.early_checkout_minutes or 0,
        "flags": flags,
        "scheduled": scheduled,
    }


@transaction.atomic
def mark_attendance_event(request, event_type, latitude=None, longitude=None, accuracy=None, client_timestamp=None):
    user = request.user
    settings = AttendanceSettings.load()
    now = now_local()
    day = now.date()
    clock = now.time().replace(microsecond=0)

    if event_type not in AttendanceEvent.EventType.values:
        raise ValidationError({"detail": "Invalid attendance event."})

    if AttendanceEvent.objects.filter(user=user, date=day, event_type=event_type).exists():
        raise ValidationError({"detail": "This attendance event is already submitted for today."})

    if event_type == AttendanceEvent.EventType.CHECK_OUT:
        if not AttendanceEvent.objects.filter(
            user=user, date=day, event_type=AttendanceEvent.EventType.CHECK_IN
        ).exists() and not Attendance.objects.filter(user=user, date=day, check_in__isnull=False).exists():
            raise ValidationError({"detail": "Morning check-in is required before check-out."})

    open_t, close_t = window_for(event_type, settings)
    outside_window = not _time_in_window(clock, open_t, close_t)
    if outside_window and event_type == AttendanceEvent.EventType.MIDDAY:
        _record_attempt(user, day, event_type, latitude, longitude, accuracy, None, "window", "Attendance window expired or not open yet.")
        raise ValidationError(
            {
                "detail": f"The midday verification window is {open_t.strftime('%H:%M')}–{close_t.strftime('%H:%M')} (Asia/Kolkata)."
            }
        )

    lat = lng = acc = None
    if latitude is not None and longitude is not None:
        try:
            lat = float(round_coord(latitude))
            lng = float(round_coord(longitude))
            acc = float(accuracy) if accuracy is not None else None
        except (TypeError, ValueError):
            raise ValidationError({"detail": "Invalid GPS coordinates."})

    has_office = OfficeLocation.objects.filter(is_active=True).exists()
    if settings.require_gps and has_office and (lat is None or lng is None):
        raise ValidationError({"detail": "GPS location is required to mark attendance."})

    office, distance = None, None
    inside = False
    gps_status = AttendanceEvent.GpsStatus.UNAVAILABLE
    flagged = False
    flag_reason = ""

    if lat is not None:
        office, distance = nearest_office(lat, lng)
        if not office:
            gps_status = AttendanceEvent.GpsStatus.UNAVAILABLE
            flagged = True
            flag_reason = "Office geofence is not configured. Time was recorded without distance check."
        else:
            gps_status = AttendanceEvent.GpsStatus.OK
            if acc is not None and acc > settings.max_accuracy_m:
                gps_status = AttendanceEvent.GpsStatus.INACCURATE
                _record_attempt(user, day, event_type, lat, lng, acc, distance, "accuracy", "GPS accuracy is insufficient.")
                raise ValidationError(
                    {
                        "detail": f"GPS accuracy is {int(acc)} m. Required within {settings.max_accuracy_m} m. Move outdoors and retry."
                    }
                )
            inside = distance is not None and distance <= office.radius_m
            if not inside:
                gps_status = AttendanceEvent.GpsStatus.OUTSIDE
                _record_attempt(
                    user,
                    day,
                    event_type,
                    lat,
                    lng,
                    acc,
                    distance,
                    "geofence",
                    f"Outside office by {int(distance or 0)} m (allowed {office.radius_m} m).",
                )
                _notify_admins(
                    "Outside geofence attempt",
                    f"{user.name} tried {event_type.replace('_', ' ')} {int(distance or 0)} m from {office.name}.",
                )
                raise ValidationError(
                    {
                        "detail": "You are outside the office location.",
                        "code": "OUTSIDE_GEOFENCE",
                        "distance_m": round(distance, 1) if distance is not None else None,
                        "radius_m": office.radius_m,
                        "office": office.name,
                    }
                )
            if distance and distance > 50000:
                flagged = True
                flag_reason = "Distance from office exceeds 50 km; possible spoofed location."
                gps_status = AttendanceEvent.GpsStatus.SUSPECT
            if acc is not None and acc < 1:
                flagged = True
                flag_reason = (flag_reason + " ").strip() + "Unusually precise GPS reading flagged for review."
                gps_status = AttendanceEvent.GpsStatus.SUSPECT

    address = ""
    if lat is not None:
        address = reverse_geocode(lat, lng, settings.geocoding_provider)
    if not address:
        address = "Address unavailable"

    ua = (request.META.get("HTTP_USER_AGENT") or "")[:255]
    device = "mobile" if any(x in ua.lower() for x in ("mobile", "android", "iphone", "ipad")) else "desktop"

    rec, _ = Attendance.objects.get_or_create(
        user=user,
        date=day,
        defaults={"status": Attendance.Status.PRESENT, "marked_by": user, "office": office},
    )
    if rec.status in (Attendance.Status.LEAVE, Attendance.Status.HOLIDAY, Attendance.Status.WEEKLY_OFF):
        raise ValidationError({"detail": f"Attendance is already marked as {rec.status} for today."})

    event = AttendanceEvent.objects.create(
        user=user,
        date=day,
        event_type=event_type,
        marked_at=now,
        latitude=lat,
        longitude=lng,
        accuracy_m=acc,
        address=address,
        distance_m=distance,
        inside_geofence=inside,
        gps_status=gps_status,
        office=office,
        source=AttendanceEvent.Source.GPS,
        user_agent=ua,
        device_info=device,
        flagged=flagged,
        flag_reason=flag_reason.strip(),
    )
    AttendanceAuditLog.objects.create(
        attendance=rec,
        event=event,
        actor=user,
        action="mark_event",
        snapshot={
            "event_type": event_type,
            "marked_at": now.isoformat(),
            "lat": lat,
            "lng": lng,
            "inside": inside,
            "source": "gps",
        },
    )
    refresh_day(user, day, settings)
    rec.refresh_from_db()

    if rec.is_late and event_type == AttendanceEvent.EventType.CHECK_IN:
        _notify_admins("Late arrival", f"{user.name} checked in late by {rec.late_minutes} min.")

    return rec, event


@transaction.atomic
def apply_correction(correction: AttendanceCorrection, reviewer, approve: bool, remarks=""):
    correction.reviewed_by = reviewer
    correction.reviewed_at = now_local()
    correction.remarks = remarks or correction.remarks
    if not approve:
        correction.status = AttendanceCorrection.Status.REJECTED
        correction.save()
        AttendanceAuditLog.objects.create(
            correction=correction, actor=reviewer, action="reject_correction", snapshot={"remarks": remarks}
        )
        from enterprise.models import Notification

        notify(
            correction.user,
            Notification.Kind.SYSTEM,
            "Attendance correction rejected",
            remarks or "Your attendance correction was rejected.",
            link="/attendance",
        )
        return correction

    if AttendanceEvent.objects.filter(
        user=correction.user, date=correction.date, event_type=correction.event_type
    ).exists():
        correction.status = AttendanceCorrection.Status.APPROVED
        correction.save()
        AttendanceAuditLog.objects.create(
            correction=correction,
            actor=reviewer,
            action="approve_correction_existing",
            snapshot={"note": "Original GPS event kept; correction approved without overwrite."},
        )
        return correction

    settings = AttendanceSettings.load()
    now = now_local()
    t = correction.requested_time or now.time().replace(microsecond=0)
    marked_at = timezone.make_aware(datetime.combine(correction.date, t))
    rec, _ = Attendance.objects.get_or_create(
        user=correction.user,
        date=correction.date,
        defaults={"status": Attendance.Status.PRESENT, "marked_by": reviewer},
    )
    event = AttendanceEvent.objects.create(
        user=correction.user,
        date=correction.date,
        event_type=correction.event_type,
        marked_at=marked_at,
        address="Address unavailable",
        inside_geofence=False,
        gps_status=AttendanceEvent.GpsStatus.UNAVAILABLE,
        source=AttendanceEvent.Source.CORRECTION,
        device_info="correction",
        flagged=True,
        flag_reason="Created from approved correction; original GPS was not captured.",
    )
    AttendanceAuditLog.objects.create(
        attendance=rec,
        event=event,
        correction=correction,
        actor=reviewer,
        action="approve_correction",
        snapshot={"event_type": correction.event_type, "reason": correction.reason, "original_gps_preserved": True},
    )
    correction.status = AttendanceCorrection.Status.APPROVED
    correction.save()
    refresh_day(correction.user, correction.date, settings)
    from enterprise.models import Notification

    notify(
        correction.user,
        Notification.Kind.SYSTEM,
        "Attendance correction approved",
        f"{correction.event_type.replace('_', ' ')} on {correction.date} was approved.",
        link="/attendance",
    )
    return correction
