from django.core.management.base import BaseCommand

from trading.services.search_indexing import refresh_sitemap_and_index


class Command(BaseCommand):
    help = "Refresh the sitemap and submit recent trade URLs to IndexNow."

    def handle(self, *args, **options):
        result = refresh_sitemap_and_index()
        self.stdout.write(self.style.SUCCESS(str(result)))
