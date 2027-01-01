import logging
import os
import time
from typing import Optional
from celery import shared_task
from django.utils import timezone
from trading.models import BotConfig, Trade, TradingAccount
from trading.services.binance_service import BinanceService
from trading.services import strategy_runtime
from trading.services.strategy_service import StrategyService
from trading.services.execution_service import ExecutionService

logger = logging.getLogger(__name__)

BOT_CYCLE_LOCK_PREFIX = "stockgame:bot-cycle"
BOT_CYCLE_LOCK_TTL = 600


def _acquire_cycle_lock(bot_id: int) -> bool:
    """Best-effort per-bot lock so the same bot cannot run two cycles at once.

    Celery Beat is the single trigger source, but a slow cycle can still overlap
    the next beat tick or a retry. Without this guard both runs read the same
    candle and both open a trade (duplicate position). Falls back to allowing the
    run when Redis is unavailable.
    """
    try:
        import redis

        client = redis.Redis.from_url(
            os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
        return bool(
            client.set(
                f"{BOT_CYCLE_LOCK_PREFIX}:{bot_id}",
                str(time.time()),
                nx=True,
                ex=BOT_CYCLE_LOCK_TTL,
            )
        )
    except Exception as exc:
        logger.debug("Bot-cycle lock unavailable (%s); continuing unlocked.", exc)
        return True


def _release_cycle_lock(bot_id: int) -> None:
    try:
        import redis

        client = redis.Redis.from_url(
            os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
        client.delete(f"{BOT_CYCLE_LOCK_PREFIX}:{bot_id}")
    except Exception:
        pass


def run_trading_cycle_for_bot(
    bot: BotConfig,
    binance: Optional[BinanceService] = None,
    kline_cache: Optional[dict] = None,
) -> dict:
    """Run one cycle for a bot under a per-bot lock to prevent double execution."""
    if not bot.is_active:
        return {"bot": bot.name, "status": "skipped (inactive)"}
    if bot.account_id and not bot.account.is_active:
        return {"bot": bot.name, "status": "skipped (account paused)"}

    if not _acquire_cycle_lock(bot.id):
        return {"bot": bot.name, "status": "skipped (cycle already running)"}
    try:
        return _run_bot_cycle_locked(bot, binance=binance, kline_cache=kline_cache)
    finally:
        _release_cycle_lock(bot.id)


def _run_bot_cycle_locked(
    bot: BotConfig,
    binance: Optional[BinanceService] = None,
    kline_cache: Optional[dict] = None,
) -> dict:
    """
    Executes a single cycle of the trading strategy for a given BotConfig instance:
    1. Fetches latest Binance candles (reusing cycle cache when shared across accounts)
    2. Calculates EMAs
    3. Evaluates latest completed candle for crossover
    4. Executes/Simulates trade in DB
    """
    if not bot.is_active:
        return {"bot": bot.name, "status": "skipped (inactive)"}
    if bot.account_id and not bot.account.is_active:
        return {"bot": bot.name, "status": "skipped (account paused)"}

    if binance is None:
        binance = BinanceService.for_bot(bot)

    cache_key = (binance.demo, binance.testnet, binance.market, bot.symbol, bot.interval, bot.lookback)
    if kline_cache is not None and cache_key in kline_cache:
        df = kline_cache[cache_key]
    else:
        try:
            df = binance.fetch_klines(
                symbol=bot.symbol,
                interval=bot.interval,
                lookback=bot.lookback,
            )
        except Exception:
            if binance.demo or binance.testnet:
                pub_client = BinanceService(
                    allow_env_credentials=False, demo=False, testnet=False, market=binance.market
                )
                df = pub_client.fetch_klines(
                    symbol=bot.symbol,
                    interval=bot.interval,
                    lookback=bot.lookback,
                )
            else:
                raise
        if kline_cache is not None:
            kline_cache[cache_key] = df

    open_trade = Trade.objects.filter(bot_config=bot, status='OPEN').first()
    if open_trade is not None:
        # Ratchet the running best close since entry (max for LONG, min for SHORT)
        # using closed Heikin-Ashi candles, matching the strategy's trailing exit.
        try:
            from decimal import Decimal
            from trading.services.heikin_ashi import to_heikin_ashi
            ha = to_heikin_ashi(df)
            hist = ha[ha.index >= open_trade.entry_time] if open_trade.entry_time is not None else ha
            if len(hist):
                best = float(hist['close'].max() if open_trade.side == 'LONG' else hist['close'].min())
                cur = float(open_trade.best_price) if open_trade.best_price is not None else None
                if cur is None or (open_trade.side == 'LONG' and best > cur) or (open_trade.side == 'SHORT' and best < cur):
                    open_trade.best_price = Decimal(str(round(best, 8)))
                    open_trade.save(update_fields=['best_price'])
        except Exception:
            pass
    strat = getattr(bot, 'strategy_type', 'ema') or 'ema'
    params = getattr(bot, 'strategy_params', None) or {}
    if strat in ('vwap', 'vwap_both'):
        from trading.services.vwap_strategy_service import VwapStrategyService
        signal_data = VwapStrategyService.evaluate_latest_signal(
            df,
            vwap_window=int(params.get('vwap_window', 21)),
            deviation_factor=float(params.get('deviation_factor', 0.3)),
            takeprofit_pct=float(params.get('tp_pct', 1.0)) / 100.0,
            stoploss_pct=float(params.get('sl_pct', 0.3)) / 100.0,
            allow_short=(strat == 'vwap_both'),
            open_side=open_trade.side if open_trade else None,
            open_entry_price=float(open_trade.entry_price) if open_trade else None,
        )
    elif strat == 'stddev':
        from trading.services.std_dev_strategy_service import StdDevStrategyService
        from trading.services import volatility
        # Volatility stop = 20% of the 15-day average daily move (tighter than
        # the old 35% floor, but still far above cent-sized stops).
        try:
            move15 = volatility.daily_move_points(bot.symbol, days=15, binance=binance) or 0.0
        except Exception:
            move15 = 0.0
        if move15 > 0:
            vol_stop = 0.20 * move15
        else:
            vol_stop = volatility.vol_stop_distance(bot.symbol, binance=binance) or 0.0
        min_dist = vol_stop
        signal_data = strategy_runtime.evaluate(
            'stddev', df,
            deviation_factor=float(params.get('deviation_factor', 1.4)),
            chunk_size=int(params.get('chunk_size', 500)),
            rolling=bool(params.get('rolling', True)),
            min_degree=float(params.get('min_degree', 45.0)),
            use_slope=bool(params.get('use_slope', True)),
            slope_lookback=int(params.get('slope_lookback', 50)),
            entry_vwap_window=int(params.get('entry_vwap_window', 21)),
            exit_vwap_window=int(params.get('exit_vwap_window', 9)),
            entry_confirm_bars=int(params.get('entry_confirm_bars', 1)),
            exit_confirm_bars=int(params.get('exit_confirm_bars', 1)),
            exit_body_multiplier=float(params.get('exit_body_multiplier', 0.75)),
            profit_lock_sigma=float(params.get('profit_lock_sigma', 1.25)),
            profit_lock_gap_sigma=float(params.get('profit_lock_gap_sigma', 0.75)),
            profit_arm_sigma=float(params.get('profit_arm_sigma', 1.2)),
            profit_giveback_sigma=float(params.get('profit_giveback_sigma', 0.25)),
            exit_trend_gate=int(params.get('exit_trend_gate', 1)),
            htf_vwap_timeframe=str(params.get('htf_vwap_timeframe', '1h')),
            vwap_state_entry=bool(params.get('vwap_state_entry', False)),
            use_adx=bool(params.get('use_adx', False)),
            adx_threshold=float(params.get('adx_threshold', 20.0)),
            adx_period=int(params.get('adx_period', 14)),
            entry_buffer_sigma=float(params.get('entry_buffer_sigma', 0.0)),
            band_cross_sigma=float(params.get('band_cross_sigma', 0.0)),
            state_require_slope=bool(params.get('state_require_slope', False)),
            min_distance=min_dist,
            stop_loss_sigma=float(params.get('stop_loss_sigma', 1.0)),
            trail_sigma=float(params.get('trail_sigma', 1.0)),
            slope_decay_deg=float(params.get('slope_decay_deg', 20.0)),
            slope_exit_mid_confirm=bool(params.get('slope_exit_mid_confirm', True)),
            vol_stop_distance=vol_stop,
            open_side=open_trade.side if open_trade else None,
            open_notes=open_trade.notes if open_trade else "",
            open_entry_time=open_trade.entry_time if open_trade else None,
            open_entry_price=float(open_trade.entry_price) if open_trade else None,
            open_stop_price=float(open_trade.stop_price) if (open_trade and open_trade.stop_price is not None) else None,
            open_target_price=float(open_trade.target_price) if (open_trade and open_trade.target_price is not None) else None,
        )
        # Use the same stop the strategy/backtest uses (wider of the sigma stop
        # and the volatility floor) instead of the floor alone.
        signal_data["vol_stop_distance"] = signal_data.get("stop_distance") or vol_stop or 0.0
    elif strat == 'renko':
        from trading.services.renko_strategy_service import RenkoStrategyService
        from trading.services import volatility
        vol_stop = volatility.vol_stop_distance(bot.symbol, binance=binance) or 0.0
        df_1m = None
        if bot.interval != '1m':
            try:
                df_1m = binance.fetch_klines_history(symbol=bot.symbol, interval='1m', limit=100)
            except Exception:
                try:
                    if binance.demo or binance.testnet:
                        df_1m = BinanceService(
                            allow_env_credentials=False, demo=False, testnet=False, market=binance.market
                        ).fetch_klines_history(symbol=bot.symbol, interval='1m', limit=100)
                except Exception:
                    df_1m = None
        signal_data = strategy_runtime.evaluate(
            'renko', df,
            renko_timeframe=str(params.get('renko_timeframe', '3min')),
            brick_multiplier=float(params.get('brick_multiplier', 2.0)),
            entry_bricks=int(params.get('entry_bricks', 2)),
            exit_bricks=int(params.get('exit_bricks', 2)),
            htf_vwap_timeframe=str(params.get('htf_vwap_timeframe', '15min')),
            htf_vwap_window=int(params.get('htf_vwap_window', 18)),
            entry_vwap_window=int(params.get('entry_vwap_window', 18)),
            tp_atr_mult=float(params.get('tp_atr_mult', 0.0)),
            sl_atr_mult=float(params.get('sl_atr_mult', 0.0)),
            breakeven_wait_min=int(params.get('breakeven_wait_min', 0)),
            breakeven_min_bricks=float(params.get('breakeven_min_bricks', 0.25)),
            stop_loss_bricks=float(params.get('stop_loss_bricks', 2.0)),
            profit_arm_bricks=float(params.get('profit_arm_bricks', 2.0)),
            profit_giveback_bricks=float(params.get('profit_giveback_bricks', 1.0)),
            max_entry_dist_bricks=float(params.get('max_entry_dist_bricks', 0.0)),
            vol_stop_distance=vol_stop,
            open_side=open_trade.side if open_trade else None,
            open_notes=open_trade.notes if open_trade else "",
            open_entry_time=open_trade.entry_time if open_trade else None,
            open_entry_price=float(open_trade.entry_price) if open_trade else None,
            df_1m=df_1m,
            interval=bot.interval,
        )
        signal_data["vol_stop_distance"] = signal_data.get("stop_distance") or vol_stop or 0.0
    elif strat == 'multi_timeframe':
        from trading.services.multi_timeframe_strategy_service import MultiTimeframeStrategyService
        signal_data = strategy_runtime.evaluate(
            'multi_timeframe', df,
            open_side=open_trade.side if open_trade else None,
            open_entry_price=float(open_trade.entry_price) if open_trade else None,
            open_entry_time=open_trade.entry_time if open_trade else None,
            open_stop_price=float(open_trade.stop_price) if (open_trade and open_trade.stop_price is not None) else None,
            open_best_price=float(open_trade.best_price) if (open_trade and open_trade.best_price is not None) else None,
            interval=bot.interval,
            **params,
        )
        # Store the ATR stop on the trade as the volatility stop distance.
        if signal_data.get("stop_distance"):
            signal_data["vol_stop_distance"] = signal_data["stop_distance"]
    else:
        signal_data = StrategyService.evaluate_latest_signal(
            df,
            fast_period=bot.fast_ema_period,
            slow_period=bot.slow_ema_period,
            vslow_period=bot.vslow_ema_period,
            open_side=open_trade.side if open_trade else None,
        )

    # Process execution and save trade
    exec_result = ExecutionService.process_signal(bot, signal_data, binance=binance)

    # Update last run timestamp
    bot.last_run_at = timezone.now()
    bot.save(update_fields=['last_run_at', 'updated_at'])

    return {
        "bot": bot.name,
        "account": bot.account.name if bot.account_id else "Default",
        "mode": bot.mode,
        "symbol": bot.symbol,
        "interval": bot.interval,
        "latest_price": signal_data.get("active_price"),
        "signal": signal_data.get("signal"),
        "executed": exec_result.get("executed"),
        "duplicate": exec_result.get("duplicate", False),
        "message": exec_result.get("message"),
    }


def run_all_active_bots(account_id: Optional[int] = None):
    """
    Finds all active bots (optionally scoped to one account) and runs a trading cycle for each.
    """
    if not BotConfig.objects.exists():
        default_bot = BotConfig.objects.create(
            name="BTCUSDT Default EMA Bot",
            symbol="BTCUSDT",
            interval="3m",
            fast_ema_period=20,
            slow_ema_period=50,
            initial_capital=10000.00,
            current_cash=10000.00,
            is_active=True,
        )
        active_bots = [default_bot]
    else:
        qs = BotConfig.objects.select_related('account').filter(is_active=True).order_by('account_id', 'id')
        if account_id is not None:
            qs = qs.filter(account_id=account_id)
        active_bots = [
            b for b in qs
            if not (b.account_id and not b.account.is_active)
        ]

    client_cache: dict[Optional[int], BinanceService] = {}
    kline_cache: dict = {}
    results = []
    for bot in active_bots:
        try:
            acct_key = bot.account_id
            if acct_key not in client_cache:
                client_cache[acct_key] = BinanceService.for_bot(bot)
            res = run_trading_cycle_for_bot(
                bot,
                binance=client_cache[acct_key],
                kline_cache=kline_cache,
            )
            results.append(res)
        except Exception as e:
            logger.error(f"Error running bot {bot.name}: {e}")
            results.append({
                "bot": bot.name,
                "account": bot.account.name if bot.account_id else "Default",
                "symbol": bot.symbol,
                "error": str(e),
            })

    # Auto-sync Exchange/Demo against Paper/DB: close any orphan positions already closed in Paper
    synced_accounts = set()
    for bot in active_bots:
        if not bot.account_id or bot.account_id in synced_accounts:
            continue
        synced_accounts.add(bot.account_id)
        if bot.account.environment in ('DEMO', 'TESTNET', 'LIVE') and bot.account.has_credentials:
            try:
                ExecutionService.sync_exchange_to_paper(
                    bot.account, binance=client_cache.get(bot.account_id)
                )
                ExecutionService.reconcile_account_positions(
                    bot.account, binance=client_cache.get(bot.account_id), adopt=False
                )
            except Exception as exc:
                logger.warning(f"Exchange->Paper sync skipped for {bot.account.name}: {exc}")

    return results


@shared_task(bind=True, max_retries=2, default_retry_delay=5)
def run_bot_cycle_task(self, bot_id: int) -> dict:
    """Celery task executing a single trading cycle for one BotConfig."""
    bot = BotConfig.objects.select_related('account').filter(id=bot_id).first()
    if bot is None:
        return {"bot_id": bot_id, "status": "skipped (not found)"}
    try:
        return run_trading_cycle_for_bot(bot)
    except Exception as exc:
        logger.warning("Celery bot cycle failed for Bot #%s (%s): %s", bot_id, bot.symbol, exc)
        raise self.retry(exc=exc)


@shared_task
def reconcile_active_bots_task() -> dict:
    """Periodic Celery Beat safety-net sweep that dispatches active bots in parallel."""
    qs = BotConfig.objects.select_related('account').filter(is_active=True).order_by('account_id', 'id')
    dispatched = 0
    for bot in qs:
        if bot.account_id and not bot.account.is_active:
            continue
        run_bot_cycle_task.delay(bot.id)
        dispatched += 1
    return {"dispatched": dispatched}


@shared_task
def sync_account_positions_task() -> dict:
    """Reconcile Demo/Live exchange positions with Paper/DB open trades.

    Only trades that were actually mirrored to the exchange (have a Demo/Binance
    order id) are reconciled. Paper-only instruments (e.g. symbols not listed on
    the demo testnet) are left untouched so they keep validating on paper.
    """
    results = {}
    for account in TradingAccount.objects.filter(is_active=True):
        if (account.environment or "").upper() == "PAPER" or not account.has_credentials:
            continue
        try:
            res = ExecutionService.reconcile_account_positions(account, adopt=False)
            results[account.id] = {
                "ok": res.get("ok", False),
                "closed": res.get("closed", []),
                "opened": res.get("opened", []),
                "error": res.get("error"),
            }
        except Exception as exc:
            logger.warning("Position sync failed for account %s: %s", account.id, exc)
            results[account.id] = {"ok": False, "error": str(exc)}
    return {"accounts": results}


@shared_task(bind=True, max_retries=1, default_retry_delay=30)
def optimize_bot_ai_task(self, bot_id: int, user_note: str = "") -> dict:
    """Run the AI Coach optimizer for a single bot."""
    from trading.services.ai_optimizer import optimize_bot

    bot = BotConfig.objects.select_related('account').filter(id=bot_id).first()
    if bot is None:
        return {"bot_id": bot_id, "status": "skipped (not found)"}
    try:
        return optimize_bot(bot, user_note=user_note)
    except Exception as exc:
        logger.warning("AI optimization failed for Bot #%s (%s): %s", bot_id, bot.symbol, exc)
        raise self.retry(exc=exc)


@shared_task
def optimize_account_bots_task(account_id: int, user_note: str = "") -> dict:
    """Run the AI Coach optimizer for every active bot in one account, sequentially."""
    from trading.services.ai_optimizer import acquire_lock, optimize_bot, release_lock

    lock_name = f"account:{account_id}"
    if not acquire_lock(lock_name, 3600):
        return {"account_id": account_id, "status": "skipped (account optimization already running)"}

    try:
        bots = list(
            BotConfig.objects.select_related('account')
            .filter(account_id=account_id, is_active=True)
            .order_by('id')
        )
        results = []
        for bot in bots:
            if bot.account_id and not bot.account.is_active:
                continue
            try:
                results.append(optimize_bot(bot, user_note=user_note))
            except Exception as exc:
                logger.warning("AI optimization failed for Bot #%s (%s): %s", bot.id, bot.symbol, exc)
                results.append({"bot_id": bot.id, "symbol": bot.symbol, "error": str(exc)})
            time.sleep(1.0)
        return {"account_id": account_id, "bots": len(results), "results": results}
    finally:
        release_lock(lock_name)


@shared_task
def auto_optimize_bots_task() -> dict:
    """Beat task: AI-optimize every active bot every 3 hours."""
    from trading.services.ai_optimizer import acquire_lock, optimize_bot, release_lock

    if not acquire_lock("auto", 3 * 3600 - 300):
        return {"status": "skipped (another AI optimization run is active)"}

    try:
        qs = (
            BotConfig.objects.select_related('account')
            .filter(is_active=True)
            .order_by('account_id', 'id')
        )
        results = []
        for bot in qs:
            if bot.account_id and not bot.account.is_active:
                continue
            try:
                results.append(optimize_bot(bot))
            except Exception as exc:
                logger.warning("Auto AI optimization failed for Bot #%s (%s): %s", bot.id, bot.symbol, exc)
                results.append({"bot_id": bot.id, "symbol": bot.symbol, "error": str(exc)})
            time.sleep(1.0)
        improved = sum(1 for r in results if r.get("improved"))
        return {"optimized": len(results), "improved": improved, "results": results}
    finally:
        release_lock("auto")


@shared_task
def log_portfolio_snapshots_task() -> dict:
    """Daily Beat task: store a performance snapshot per account (Sharpe etc.)."""
    import math
    from collections import defaultdict
    from trading.models import AccountStrategy, AccountTrade, PortfolioSnapshot

    results = {}
    for account in TradingAccount.objects.all():
        links = list(account.account_strategies.select_related('strategy').order_by('id'))
        use_ledger = bool(links) or account.account_trades.exists()
        if use_ledger:
            rows = list(
                AccountTrade.objects.filter(account=account, status='CLOSED', pnl__isnull=False)
                .values('pnl', 'exit_time')
            )
        else:
            rows = list(
                Trade.objects.filter(bot_config__account=account, status='CLOSED', pnl__isnull=False)
                .values('pnl', 'exit_time')
            )
        if not rows:
            continue
        capital = 0.0
        for b in account.bots.all():
            capital += float(b.initial_capital or 0)
        if capital <= 0:
            capital = sum(float(lnk.allocated_capital or 0) for lnk in links if lnk.is_active)
        if capital <= 0:
            capital = 10000.0 * max(1, account.bots.count())
        active_links = [lnk for lnk in links if lnk.is_active]
        snapshot_strategy_id = active_links[0].strategy_id if len(active_links) == 1 else None

        by_day = defaultdict(float)
        pnls = []
        for r in rows:
            p = float(r['pnl'] or 0)
            pnls.append(p)
            d = r['exit_time'].date() if r['exit_time'] else None
            if d is not None:
                by_day[d] += p
        days_sorted = sorted(by_day)
        rets = [by_day[d] / capital for d in days_sorted]
        n_days = len(rets)
        mean = sum(rets) / n_days if n_days else 0.0
        sd = math.sqrt(sum((x - mean) ** 2 for x in rets) / (n_days - 1)) if n_days > 1 else 0.0
        dsd = math.sqrt(sum(min(0.0, x) ** 2 for x in rets) / n_days) if n_days else 0.0
        sharpe = (mean / sd * math.sqrt(365.0)) if sd > 0 else 0.0
        sortino = (mean / dsd * math.sqrt(365.0)) if dsd > 0 else 0.0
        equity = 0.0; peak = 0.0; mdd = 0.0
        for p in pnls:
            equity += p; peak = max(peak, equity); mdd = max(mdd, peak - equity)
        wins = sum(1 for p in pnls if p > 0)
        losses = len(pnls) - wins
        gp = sum(p for p in pnls if p > 0)
        gl = -sum(p for p in pnls if p < 0)
        net = sum(pnls)
        pf = (gp / gl) if gl > 0 else (0.0)
        calmar = (net / mdd) if mdd > 0 else 0.0
        snap = PortfolioSnapshot.objects.create(
            account=account,
            strategy_id=snapshot_strategy_id,
            trades=len(pnls), wins=wins, losses=losses,
            win_rate=round((wins / len(pnls) * 100.0) if pnls else 0.0, 2),
            net_pnl=round(net, 4), profit_factor=round(pf, 4),
            max_drawdown=round(mdd, 4), sharpe=round(sharpe, 4),
            sortino=round(sortino, 4), calmar=round(calmar, 4),
            avg_daily_pnl=round((net / n_days) if n_days else 0.0, 4),
            days=n_days, meta={'capital': capital},
        )
        results[account.id] = {
            'trades': snap.trades, 'net': float(snap.net_pnl),
            'sharpe': float(snap.sharpe), 'sortino': float(snap.sortino),
            'calmar': float(snap.calmar),
        }
    return {'accounts': results}


@shared_task(bind=True, max_retries=2, default_retry_delay=60)
def strategy_report_task(self) -> dict:
    """Email the 3-hour strategy report (positions, graded trades, AI review)."""
    from trading.services.strategy_report import build_and_send_report

    try:
        return build_and_send_report()
    except Exception as exc:
        logger.exception("Strategy report failed: %s", exc)
        raise self.retry(exc=exc)


@shared_task
def trade_open_emails_task() -> dict:
    """Email a chart + summary for every newly opened trade."""
    from trading.services.trade_close_alerts import send_trade_open_emails

    try:
        return send_trade_open_emails()
    except Exception as exc:
        logger.exception("Trade-open email task failed: %s", exc)
        return {"sent": 0, "error": str(exc)}


@shared_task
def sitemap_refresh_task() -> dict:
    """Refresh the sitemap and submit recent trade URLs to IndexNow."""
    from trading.services.search_indexing import refresh_sitemap_and_index

    try:
        return refresh_sitemap_and_index()
    except Exception as exc:
        logger.exception("Sitemap refresh task failed: %s", exc)
        return {"indexnow": f"error: {exc}"}


@shared_task
def trade_close_emails_task() -> dict:
    """Email a chart + summary for every newly closed trade."""
    from trading.services.trade_close_alerts import send_trade_close_emails

    try:
        return send_trade_close_emails()
    except Exception as exc:
        logger.exception("Trade-close email task failed: %s", exc)
        return {"sent": 0, "error": str(exc)}


@shared_task(bind=True, max_retries=2, default_retry_delay=120)
def post_strategy_cards_task(self) -> dict:
    """Post the live strategy cards to X once a day."""
    import os

    provider = os.getenv("SOCIAL_PROVIDER", "x").strip().lower()
    if provider == "buffer":
        from trading.services.buffer_poster import is_configured, post_strategy_cards_buffer

        if not is_configured():
            return {"posted": False, "provider": "buffer", "reason": "BUFFER_API_KEY is not configured"}
        post = post_strategy_cards_buffer
    else:
        from trading.services.x_poster import is_configured, post_strategy_cards

        if not is_configured():
            return {"posted": False, "provider": "x", "reason": "X API credentials are not configured"}
        post = post_strategy_cards
    try:
        return post()
    except Exception as exc:
        logger.exception("X card post failed: %s", exc)
        raise self.retry(exc=exc)
