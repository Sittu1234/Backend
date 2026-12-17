import os
import sys

from django.apps import AppConfig


class AttendanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "attendance"

    def ready(self):
        cmd = " ".join(sys.argv)
        if any(flag in cmd for flag in ("migrate", "makemigrations", "collectstatic", "test", "shell", "auto_checkout")):
            return
        if "runserver" in sys.argv and os.environ.get("RUN_MAIN") != "true":
            return
        from .services import start_auto_checkout_loop

        start_auto_checkout_loop()
