from django.apps import AppConfig


class EnterpriseConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "enterprise"
    verbose_name = "Enterprise Company Management"

    def ready(self):
        from django.db.models.signals import post_save

        from .google_sheet import push_lead
        from .models import Lead

        def on_lead_save(sender, instance, **kwargs):
            try:
                push_lead(instance)
            except Exception:
                return

        post_save.connect(on_lead_save, sender=Lead, dispatch_uid="lead-google-sheet-push")
