from django.core.management.base import BaseCommand

import os
from pathlib import Path

from trading.services.x_poster import CARD_SLUGS, render_card_png


class Command(BaseCommand):
    help = "Render strategy cards and post them to X/Twitter."

    def add_arguments(self, parser):
        parser.add_argument("--strategy", action="append", choices=CARD_SLUGS, help="Repeat to post selected cards.")
        parser.add_argument("--text", default="", help="Tweet text override.")
        parser.add_argument("--provider", choices=("x", "buffer"), default=os.getenv("SOCIAL_PROVIDER", "x"))
        parser.add_argument("--dry-run", action="store_true", help="Render PNGs only; do not post.")

    def handle(self, *args, **options):
        slugs = tuple(options["strategy"] or CARD_SLUGS)
        if options["dry_run"]:
            out = Path("/tmp/quantbots-cards")
            out.mkdir(parents=True, exist_ok=True)
            for slug in slugs:
                path = render_card_png(slug, out)
                self.stdout.write(self.style.SUCCESS(f"{slug}: {path}"))
            return
        provider = options["provider"]
        if provider == "buffer":
            from trading.services.buffer_poster import is_configured, post_strategy_cards_buffer

            if not is_configured():
                self.stderr.write(self.style.ERROR("Set BUFFER_API_KEY (and optionally BUFFER_ORGANIZATION_ID / BUFFER_CHANNEL_ID)."))
                return
            result = post_strategy_cards_buffer(slugs=slugs, text=options["text"] or None)
        else:
            from trading.services.x_poster import is_configured, post_strategy_cards

            if not is_configured():
                self.stderr.write(self.style.ERROR("Set X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN and X_ACCESS_SECRET."))
                return
            result = post_strategy_cards(slugs=slugs, text=options["text"] or None)
        self.stdout.write(self.style.SUCCESS(str(result)))
