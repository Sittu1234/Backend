from datetime import time as dtime

from django.conf import settings
from django.db import models


class OfficeLocation(models.Model):
    name = models.CharField(max_length=120)
    address = models.CharField(max_length=255, blank=True)
    latitude = models.DecimalField(max_digits=10, decimal_places=7)
    longitude = models.DecimalField(max_digits=10, decimal_places=7)
    radius_m = models.PositiveIntegerField(default=150)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class AttendanceSettings(models.Model):
    """Singleton (pk=1). Configurable company attendance policy."""

    morning_time = models.TimeField(default=dtime(9, 0))
    midday_time = models.TimeField(default=dtime(13, 0))
    evening_time = models.TimeField(default=dtime(17, 0))
    grace_minutes = models.PositiveIntegerField(default=15)
    early_checkout_grace_minutes = models.PositiveIntegerField(default=15)
    half_day_hours = models.DecimalField(max_digits=4, decimal_places=2, default=4)
    require_gps = models.BooleanField(default=True)
    max_accuracy_m = models.PositiveIntegerField(default=100)
    allow_correction_requests = models.BooleanField(default=True)
    morning_open = models.TimeField(default=dtime(6, 0))
    morning_close = models.TimeField(default=dtime(23, 59, 59))
    midday_open = models.TimeField(default=dtime(11, 0))
    midday_close = models.TimeField(default=dtime(16, 0))
    evening_open = models.TimeField(default=dtime(16, 0))
    evening_close = models.TimeField(default=dtime(23, 59, 59))
    geocoding_provider = models.CharField(
        max_length=20,
        default="auto",
        help_text="auto | google | nominatim",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "Attendance settings"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class Attendance(models.Model):
    class Status(models.TextChoices):
        PRESENT = "present", "Present"
        ABSENT = "absent", "Absent"
        HALF_DAY = "half_day", "Half Day"
        LEAVE = "leave", "Leave"
        HOLIDAY = "holiday", "Holiday"
        WEEKLY_OFF = "weekly_off", "Weekly Off"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="attendance_records"
    )
    date = models.DateField(db_index=True)
    check_in = models.TimeField(null=True, blank=True)
    check_out = models.TimeField(null=True, blank=True)
    midday_at = models.TimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PRESENT)
    notes = models.CharField(max_length=255, blank=True)
    late_minutes = models.PositiveIntegerField(default=0)
    early_checkout_minutes = models.PositiveIntegerField(default=0)
    working_minutes = models.PositiveIntegerField(default=0)
    is_late = models.BooleanField(default=False)
    missing_events = models.CharField(max_length=80, blank=True)
    office = models.ForeignKey(
        OfficeLocation, null=True, blank=True, on_delete=models.SET_NULL, related_name="attendance_days"
    )
    marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="attendance_marked",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "user__name"]
        unique_together = ("user", "date")

    def __str__(self):
        return f"{self.user} {self.date} {self.status}"


class AttendanceEvent(models.Model):
    class EventType(models.TextChoices):
        CHECK_IN = "check_in", "Morning Check-in"
        MIDDAY = "midday", "Midday Verification"
        CHECK_OUT = "check_out", "Evening Check-out"

    class Source(models.TextChoices):
        GPS = "gps", "GPS"
        CORRECTION = "correction", "Approved correction"
        ADMIN = "admin", "Admin mark"

    class GpsStatus(models.TextChoices):
        OK = "ok", "Verified"
        OUTSIDE = "outside", "Outside geofence"
        INACCURATE = "inaccurate", "Low GPS accuracy"
        UNAVAILABLE = "unavailable", "No GPS"
        SUSPECT = "suspect", "Flagged for review"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="attendance_events"
    )
    date = models.DateField(db_index=True)
    event_type = models.CharField(max_length=20, choices=EventType.choices, db_index=True)
    marked_at = models.DateTimeField()
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    accuracy_m = models.FloatField(null=True, blank=True)
    address = models.CharField(max_length=255, blank=True, default="Address unavailable")
    distance_m = models.FloatField(null=True, blank=True)
    inside_geofence = models.BooleanField(default=False)
    gps_status = models.CharField(max_length=20, choices=GpsStatus.choices, default=GpsStatus.UNAVAILABLE)
    office = models.ForeignKey(
        OfficeLocation, null=True, blank=True, on_delete=models.SET_NULL, related_name="events"
    )
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.GPS)
    user_agent = models.CharField(max_length=255, blank=True)
    device_info = models.CharField(max_length=120, blank=True)
    flagged = models.BooleanField(default=False, db_index=True)
    flag_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "event_type"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "date", "event_type"],
                name="uniq_attendance_event_user_date_type",
            )
        ]
        indexes = [models.Index(fields=["user", "date"])]


class AttendancePunchAttempt(models.Model):
    """Failed or blocked GPS punches (outside geofence, window, accuracy)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="attendance_attempts"
    )
    date = models.DateField(db_index=True)
    event_type = models.CharField(max_length=20, db_index=True)
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    accuracy_m = models.FloatField(null=True, blank=True)
    distance_m = models.FloatField(null=True, blank=True)
    reason = models.CharField(max_length=80)
    detail = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class AttendanceCorrection(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="attendance_corrections"
    )
    date = models.DateField(db_index=True)
    event_type = models.CharField(max_length=20, choices=AttendanceEvent.EventType.choices)
    reason = models.TextField()
    document = models.FileField(upload_to="attendance_corrections/", blank=True, null=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    remarks = models.CharField(max_length=255, blank=True)
    requested_time = models.TimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="attendance_reviews",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]


class AttendanceAuditLog(models.Model):
    attendance = models.ForeignKey(
        Attendance, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs"
    )
    event = models.ForeignKey(
        AttendanceEvent, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs"
    )
    correction = models.ForeignKey(
        AttendanceCorrection, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    action = models.CharField(max_length=40)
    snapshot = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
