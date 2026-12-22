from django.urls import path

from .views import customer_report, daily_report, dashboard, monthly_report
from .work_views import work_report_calendar, work_reports

urlpatterns = [
    path("dashboard/", dashboard),
    path("daily/", daily_report),
    path("monthly/", monthly_report),
    path("customers/", customer_report),
    path("work/", work_reports),
    path("work/calendar/", work_report_calendar),
]
