from django.core.management.base import BaseCommand

from trading.services.trade_close_alerts import send_trade_open_emails


class Command(BaseCommand):
    help = "Email a chart + summary for every newly opened trade."

    def handle(self, *args, **options):
        result = send_trade_open_emails()
        self.stdout.write(self.style.SUCCESS(str(result)))
