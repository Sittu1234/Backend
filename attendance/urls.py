from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import AttendanceCorrectionViewSet, AttendanceViewSet, OfficeLocationViewSet, attendance_rules

router = DefaultRouter()
router.register("offices", OfficeLocationViewSet, basename="attendance-offices")
router.register("corrections", AttendanceCorrectionViewSet, basename="attendance-corrections")
router.register("", AttendanceViewSet, basename="attendance")

urlpatterns = [
    path("rules/", attendance_rules),
    path("", include(router.urls)),
]
