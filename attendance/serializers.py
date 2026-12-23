from rest_framework import serializers

from .services import attendance_process, gps_schema_ready
from .models import (
    Attendance,
    AttendanceCorrection,
    AttendanceEvent,
    AttendancePunchAttempt,
    AttendanceSettings,
    OfficeLocation,
)


class AttendanceSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source="user.name", read_only=True)
    employee_id = serializers.CharField(source="user.employee_id", read_only=True)
    user_role = serializers.CharField(source="user.role", read_only=True)
    marked_by_name = serializers.CharField(source="marked_by.name", read_only=True)
    office_name = serializers.SerializerMethodField()
    process = serializers.SerializerMethodField()

    class Meta:
        model = Attendance
        fields = (
            "id",
            "user",
            "user_name",
            "employee_id",
            "user_role",
            "date",
            "check_in",
            "check_out",
            "midday_at",
            "status",
            "notes",
            "late_minutes",
            "early_checkout_minutes",
            "working_minutes",
            "is_late",
            "missing_events",
            "office",
            "office_name",
            "process",
            "marked_by",
            "marked_by_name",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "marked_by", "created_at", "updated_at")

    def get_office_name(self, obj):
        office = getattr(obj, "office", None)
        return getattr(office, "name", "") or ""

    def get_process(self, obj):
        try:
            settings = self.context.get("att_settings")
            if settings is None:
                settings = AttendanceSettings.load()
                self.context["att_settings"] = settings
            return attendance_process(obj, settings)
        except Exception:
            return None

    def get_fields(self):
        fields = super().get_fields()
        if not gps_schema_ready():
            for key in (
                "midday_at",
                "late_minutes",
                "early_checkout_minutes",
                "working_minutes",
                "is_late",
                "missing_events",
                "office",
                "office_name",
            ):
                fields.pop(key, None)
        return fields


class AttendanceEventSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source="user.name", read_only=True)
    employee_id = serializers.CharField(source="user.employee_id", read_only=True)
    office_name = serializers.SerializerMethodField()
    office_lat = serializers.SerializerMethodField()
    office_lng = serializers.SerializerMethodField()

    def get_office_name(self, obj):
        office = getattr(obj, "office", None)
        return getattr(office, "name", "") or ""

    def get_office_lat(self, obj):
        office = getattr(obj, "office", None)
        return getattr(office, "latitude", None)

    def get_office_lng(self, obj):
        office = getattr(obj, "office", None)
        return getattr(office, "longitude", None)

    class Meta:
        model = AttendanceEvent
        fields = (
            "id",
            "user",
            "user_name",
            "employee_id",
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
            "office",
            "office_name",
            "office_lat",
            "office_lng",
            "source",
            "device_info",
            "flagged",
            "flag_reason",
            "created_at",
        )
        read_only_fields = fields


class OfficeLocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = OfficeLocation
        fields = (
            "id",
            "name",
            "address",
            "latitude",
            "longitude",
            "radius_m",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "created_at", "updated_at")

    def to_internal_value(self, data):
        from .geo import round_coord

        payload = dict(data)
        if payload.get("latitude") not in (None, ""):
            payload["latitude"] = str(round_coord(payload.get("latitude")))
        if payload.get("longitude") not in (None, ""):
            payload["longitude"] = str(round_coord(payload.get("longitude")))
        return super().to_internal_value(payload)


class AttendanceSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttendanceSettings
        fields = (
            "morning_time",
            "midday_time",
            "evening_time",
            "grace_minutes",
            "early_checkout_grace_minutes",
            "half_day_hours",
            "require_gps",
            "max_accuracy_m",
            "allow_correction_requests",
            "morning_open",
            "morning_close",
            "midday_open",
            "midday_close",
            "evening_open",
            "evening_close",
            "geocoding_provider",
            "updated_at",
        )
        read_only_fields = ("updated_at",)


class AttendanceCorrectionSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source="user.name", read_only=True)
    employee_id = serializers.CharField(source="user.employee_id", read_only=True)
    reviewed_by_name = serializers.CharField(source="reviewed_by.name", read_only=True)

    class Meta:
        model = AttendanceCorrection
        fields = (
            "id",
            "user",
            "user_name",
            "employee_id",
            "date",
            "event_type",
            "reason",
            "document",
            "status",
            "remarks",
            "requested_time",
            "reviewed_by",
            "reviewed_by_name",
            "reviewed_at",
            "created_at",
        )
        read_only_fields = (
            "id",
            "user",
            "status",
            "reviewed_by",
            "reviewed_at",
            "created_at",
        )


class AttendancePunchAttemptSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source="user.name", read_only=True)

    class Meta:
        model = AttendancePunchAttempt
        fields = (
            "id",
            "user",
            "user_name",
            "date",
            "event_type",
            "latitude",
            "longitude",
            "accuracy_m",
            "distance_m",
            "reason",
            "detail",
            "created_at",
        )
