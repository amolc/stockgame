import logging
import time
from django.core.management.base import BaseCommand
from trading.models import BotConfig, TradingAccount
from trading.services.binance_service import BinanceService

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Run the centralized Market Data & User Stream WebSocket Hub. "
        "Writes live prices/klines/account snapshots to Redis only; bot cycles are "
        "triggered exclusively by Celery Beat."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--sync-interval",
            type=int,
            default=30,
            help="How often (seconds) to refresh active bot/account subscriptions from DB (default: 30)",
        )

    def handle(self, *args, **options):
        sync_interval = max(5, int(options["sync_interval"]))
        self.stdout.write(self.style.SUCCESS("[WS-HUB] Starting centralized Binance Market & User Stream Hub..."))
        self.stdout.write(
            self.style.NOTICE(
                "[WS-HUB] Data-only mode: bot cycles are triggered by Celery Beat, not by this hub."
            )
        )

        try:
            while True:
                self._sync_subscriptions()
                time.sleep(sync_interval)
        except KeyboardInterrupt:
            self.stdout.write(self.style.NOTICE("[WS-HUB] Stopped gracefully."))

    def _sync_subscriptions(self) -> None:
        bots = list(BotConfig.objects.select_related("account").filter(is_active=True))
        seen_klines: set[tuple] = set()
        seen_accounts: set[int] = set()

        for bot in bots:
            if bot.account_id and not bot.account.is_active:
                continue
            svc = BinanceService.for_bot(bot)
            env_key = (svc.demo, svc.testnet, svc.market)
            kline_key = (env_key, bot.symbol.upper(), bot.interval)
            if kline_key not in seen_klines:
                seen_klines.add(kline_key)
                try:
                    # Seeds Redis + subscribes to @miniTicker and @kline_<interval>
                    svc.fetch_klines(bot.symbol, interval=bot.interval, lookback=bot.lookback)
                except Exception as exc:
                    logger.warning("[WS-HUB] Kline seed failed for %s %s: %s", bot.symbol, bot.interval, exc)

            if bot.account_id and bot.account_id not in seen_accounts:
                seen_accounts.add(bot.account_id)
                acct = bot.account
                if acct.environment != "PAPER" and acct.has_credentials:
                    try:
                        svc.get_account_balances(bot.symbol)
                    except Exception as exc:
                        logger.warning("[WS-HUB] Account seed failed for %s: %s", acct.name, exc)

        # Also keep active authenticated accounts subscribed even if all their bots are paused
        for acct in TradingAccount.objects.filter(is_active=True):
            if acct.id in seen_accounts or acct.environment == "PAPER" or not acct.has_credentials:
                continue
            try:
                BinanceService.from_account(acct).get_account_balances("BTCUSDT")
            except Exception as exc:
                logger.warning("[WS-HUB] Account seed failed for %s: %s", acct.name, exc)
