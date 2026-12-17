from django.core.management.base import BaseCommand

from attendance.services import close_forgotten_checkouts


class Command(BaseCommand):
    help = "Check out employees who checked in and did not check out by 7:00 PM."

    def handle(self, *args, **options):
        closed = close_forgotten_checkouts()
        self.stdout.write(self.style.SUCCESS(f"Auto check-out closed {closed} open punch(es)."))
