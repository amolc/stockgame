import logging
import time
from django.core.management.base import BaseCommand
from trading.models import BotConfig, TradingAccount
from trading.services.binance_service import BinanceService
from trading.services.binance_ws import ws_manager
from trading.tasks import run_bot_cycle_task

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Run the centralized Market Data & User Stream WebSocket Hub (writes to Redis and dispatches Celery tasks on candle close)"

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

        def on_candle_closed(env_key, symbol, interval):
            demo, testnet, market = env_key
            bots = BotConfig.objects.select_related("account").filter(
                is_active=True,
                symbol=symbol,
                interval=interval,
            )
            dispatched = 0
            for bot in bots:
                if bot.account_id and not bot.account.is_active:
                    continue
                svc = BinanceService.for_bot(bot)
                if (svc.demo, svc.testnet, svc.market) != (demo, testnet, market):
                    continue
                run_bot_cycle_task.delay(bot.id)
                dispatched += 1
            if dispatched:
                self.stdout.write(
                    f"[WS-HUB] Candle closed: {symbol} {interval} ({market}) -> dispatched {dispatched} Celery task(s)"
                )

        ws_manager.register_candle_close_callback(on_candle_closed)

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
