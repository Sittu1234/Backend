from django.contrib import admin

from .models import (
    Attendance,
    AttendanceAuditLog,
    AttendanceCorrection,
    AttendanceEvent,
    AttendancePunchAttempt,
    AttendanceSettings,
    OfficeLocation,
)


@admin.register(Attendance)
class AttendanceAdmin(admin.ModelAdmin):
    list_display = ("user", "date", "status", "check_in", "midday_at", "check_out", "is_late")
    list_filter = ("status", "date", "is_late")
    search_fields = ("user__name", "user__employee_id")


@admin.register(AttendanceEvent)
class AttendanceEventAdmin(admin.ModelAdmin):
    list_display = ("user", "date", "event_type", "marked_at", "gps_status", "inside_geofence", "flagged")
    list_filter = ("event_type", "gps_status", "flagged")
    search_fields = ("user__name", "address")
    readonly_fields = (
        "user",
        "date",
        "event_type",
        "marked_at",
        "latitude",
        "longitude",
        "accuracy_m",
        "address",
        "distance_m",
        "inside_geofence",
        "gps_status",
        "source",
        "user_agent",
        "device_info",
        "flagged",
        "flag_reason",
        "created_at",
    )


@admin.register(OfficeLocation)
class OfficeLocationAdmin(admin.ModelAdmin):
    list_display = ("name", "latitude", "longitude", "radius_m", "is_active")


@admin.register(AttendanceSettings)
class AttendanceSettingsAdmin(admin.ModelAdmin):
    list_display = ("morning_time", "midday_time", "evening_time", "grace_minutes", "require_gps")


@admin.register(AttendanceCorrection)
class AttendanceCorrectionAdmin(admin.ModelAdmin):
    list_display = ("user", "date", "event_type", "status", "created_at")
    list_filter = ("status", "event_type")


@admin.register(AttendancePunchAttempt)
class AttendancePunchAttemptAdmin(admin.ModelAdmin):
    list_display = ("user", "date", "event_type", "reason", "distance_m", "created_at")


@admin.register(AttendanceAuditLog)
class AttendanceAuditLogAdmin(admin.ModelAdmin):
    list_display = ("action", "actor", "created_at")
    readonly_fields = ("attendance", "event", "correction", "actor", "action", "snapshot", "created_at")
