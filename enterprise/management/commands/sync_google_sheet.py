from django.core.management.base import BaseCommand, CommandError

from enterprise.google_sheet import SheetError, sync_sheet


class Command(BaseCommand):
    help = "Pull leads from the Google Sheet and write newer SPARS edits back."

    def handle(self, *args, **options):
        try:
            stats = sync_sheet()
        except SheetError as exc:
            raise CommandError(str(exc)) from exc
        tabs = ", ".join(f"{name} {count}" for name, count in (stats.get("tabs") or {}).items())
        self.stdout.write(
            f"Google Sheet '{stats['sheet']}': {stats['created']} created, {stats['updated']} updated, {stats['pushed']} pushed, {stats['skipped']} skipped."
        )
        if tabs:
            self.stdout.write(tabs)
