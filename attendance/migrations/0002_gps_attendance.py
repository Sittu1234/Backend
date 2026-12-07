from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("attendance", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="OfficeLocation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("address", models.CharField(blank=True, max_length=255)),
                ("latitude", models.DecimalField(decimal_places=7, max_digits=10)),
                ("longitude", models.DecimalField(decimal_places=7, max_digits=10)),
                ("radius_m", models.PositiveIntegerField(default=150)),
                ("is_active", models.BooleanField(db_index=True, default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"ordering": ["name"]},
        ),
        migrations.CreateModel(
            name="AttendanceSettings",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("morning_time", models.TimeField(default="09:00:00")),
                ("midday_time", models.TimeField(default="13:00:00")),
                ("evening_time", models.TimeField(default="17:00:00")),
                ("grace_minutes", models.PositiveIntegerField(default=15)),
                ("early_checkout_grace_minutes", models.PositiveIntegerField(default=15)),
                ("half_day_hours", models.DecimalField(decimal_places=2, default=4, max_digits=4)),
                ("require_gps", models.BooleanField(default=True)),
                ("max_accuracy_m", models.PositiveIntegerField(default=100)),
                ("allow_correction_requests", models.BooleanField(default=True)),
                ("morning_open", models.TimeField(default="07:00:00")),
                ("morning_close", models.TimeField(default="12:30:00")),
                ("midday_open", models.TimeField(default="12:00:00")),
                ("midday_close", models.TimeField(default="15:30:00")),
                ("evening_open", models.TimeField(default="16:00:00")),
                ("evening_close", models.TimeField(default="22:00:00")),
                ("geocoding_provider", models.CharField(default="auto", help_text="auto | google | nominatim", max_length=20)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"verbose_name_plural": "Attendance settings"},
        ),
        migrations.AddField(
            model_name="attendance",
            name="early_checkout_minutes",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="attendance",
            name="is_late",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="attendance",
            name="late_minutes",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="attendance",
            name="midday_at",
            field=models.TimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="attendance",
            name="missing_events",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.AddField(
            model_name="attendance",
            name="working_minutes",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AlterField(
            model_name="attendance",
            name="status",
            field=models.CharField(
                choices=[
                    ("present", "Present"),
                    ("absent", "Absent"),
                    ("half_day", "Half Day"),
                    ("leave", "Leave"),
                    ("holiday", "Holiday"),
                    ("weekly_off", "Weekly Off"),
                ],
                default="present",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="attendance",
            name="office",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="attendance_days",
                to="attendance.officelocation",
            ),
        ),
        migrations.CreateModel(
            name="AttendanceEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("date", models.DateField(db_index=True)),
                (
                    "event_type",
                    models.CharField(
                        choices=[
                            ("check_in", "Morning Check-in"),
                            ("midday", "Midday Verification"),
                            ("check_out", "Evening Check-out"),
                        ],
                        db_index=True,
                        max_length=20,
                    ),
                ),
                ("marked_at", models.DateTimeField()),
                ("latitude", models.DecimalField(blank=True, decimal_places=7, max_digits=10, null=True)),
                ("longitude", models.DecimalField(blank=True, decimal_places=7, max_digits=10, null=True)),
                ("accuracy_m", models.FloatField(blank=True, null=True)),
                ("address", models.CharField(blank=True, default="Address unavailable", max_length=255)),
                ("distance_m", models.FloatField(blank=True, null=True)),
                ("inside_geofence", models.BooleanField(default=False)),
                (
                    "gps_status",
                    models.CharField(
                        choices=[
                            ("ok", "Verified"),
                            ("outside", "Outside geofence"),
                            ("inaccurate", "Low GPS accuracy"),
                            ("unavailable", "No GPS"),
                            ("suspect", "Flagged for review"),
                        ],
                        default="unavailable",
                        max_length=20,
                    ),
                ),
                (
                    "source",
                    models.CharField(
                        choices=[
                            ("gps", "GPS"),
                            ("correction", "Approved correction"),
                            ("admin", "Admin mark"),
                        ],
                        default="gps",
                        max_length=20,
                    ),
                ),
                ("user_agent", models.CharField(blank=True, max_length=255)),
                ("device_info", models.CharField(blank=True, max_length=120)),
                ("flagged", models.BooleanField(db_index=True, default=False)),
                ("flag_reason", models.CharField(blank=True, max_length=255)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "office",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="events",
                        to="attendance.officelocation",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="attendance_events",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["-date", "event_type"]},
        ),
        migrations.AddConstraint(
            model_name="attendanceevent",
            constraint=models.UniqueConstraint(
                fields=("user", "date", "event_type"), name="uniq_attendance_event_user_date_type"
            ),
        ),
        migrations.AddIndex(
            model_name="attendanceevent",
            index=models.Index(fields=["user", "date"], name="attendance__user_id_date_idx"),
        ),
        migrations.CreateModel(
            name="AttendancePunchAttempt",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("date", models.DateField(db_index=True)),
                ("event_type", models.CharField(db_index=True, max_length=20)),
                ("latitude", models.DecimalField(blank=True, decimal_places=7, max_digits=10, null=True)),
                ("longitude", models.DecimalField(blank=True, decimal_places=7, max_digits=10, null=True)),
                ("accuracy_m", models.FloatField(blank=True, null=True)),
                ("distance_m", models.FloatField(blank=True, null=True)),
                ("reason", models.CharField(max_length=80)),
                ("detail", models.CharField(blank=True, max_length=255)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="attendance_attempts",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.CreateModel(
            name="AttendanceCorrection",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("date", models.DateField(db_index=True)),
                (
                    "event_type",
                    models.CharField(
                        choices=[
                            ("check_in", "Morning Check-in"),
                            ("midday", "Midday Verification"),
                            ("check_out", "Evening Check-out"),
                        ],
                        max_length=20,
                    ),
                ),
                ("reason", models.TextField()),
                ("document", models.FileField(blank=True, null=True, upload_to="attendance_corrections/")),
                (
                    "status",
                    models.CharField(
                        choices=[("pending", "Pending"), ("approved", "Approved"), ("rejected", "Rejected")],
                        db_index=True,
                        default="pending",
                        max_length=20,
                    ),
                ),
                ("remarks", models.CharField(blank=True, max_length=255)),
                ("requested_time", models.TimeField(blank=True, null=True)),
                ("reviewed_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "reviewed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="attendance_reviews",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="attendance_corrections",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.CreateModel(
            name="AttendanceAuditLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("action", models.CharField(max_length=40)),
                ("snapshot", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "actor",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "attendance",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="audit_logs",
                        to="attendance.attendance",
                    ),
                ),
                (
                    "correction",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="audit_logs",
                        to="attendance.attendancecorrection",
                    ),
                ),
                (
                    "event",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="audit_logs",
                        to="attendance.attendanceevent",
                    ),
                ),
            ],
            options={"ordering": ["-created_at"]},
        ),
    ]
