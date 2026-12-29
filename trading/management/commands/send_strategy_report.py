from django.core.management.base import BaseCommand

from trading.services.strategy_report import build_and_send_report, collect_snapshot, render_text


class Command(BaseCommand):
    help = "Send (or preview) the 3-hour strategy report email."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Print the report body without calling AI or sending email.",
        )

    def handle(self, *args, **options):
        if options["dry_run"]:
            snapshot = collect_snapshot()
            text = render_text(snapshot, {"error": "dry run (AI skipped)", "analysis": {}})
            self.stdout.write(text)
            return
        result = build_and_send_report()
        self.stdout.write(self.style.SUCCESS(str(result)))
