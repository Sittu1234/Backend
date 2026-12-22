from django.conf import settings
from django.db import models
from django.utils import timezone


class DailyWorkReport(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="daily_work_reports",
    )
    report_date = models.DateField(default=timezone.localdate, db_index=True)
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["user__name"]
        constraints = [
            models.UniqueConstraint(fields=["user", "report_date"], name="uniq_daily_work_report_user_date"),
        ]

    def __str__(self):
        return f"{self.user_id} {self.report_date}"
