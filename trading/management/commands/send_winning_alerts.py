from django.core.management.base import BaseCommand

from trading.services.position_alerts import send_winning_position_alerts


class Command(BaseCommand):
    help = "Email a chart screenshot for every winning open position older than 1 hour."

    def handle(self, *args, **options):
        result = send_winning_position_alerts()
        self.stdout.write(self.style.SUCCESS(str(result)))
