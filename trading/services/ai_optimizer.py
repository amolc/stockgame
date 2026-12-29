"""Server-side AI Coach optimizer.

Runs the same backtest + AI analysis pipeline used by the simulator modal, but
without a browser: fetch history, backtest, ask Gemini for improvements,
validate the proposal on the same data, and persist only validated gains.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, List, Optional

from trading.models import AIAnalysisLog, BotConfig
from trading.services.ai_coach import analyze_simulation, build_simulation_log, validate_suggestions
from trading.services.binance_service import BinanceService

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL = "3m"
HISTORY_LIMIT = 10000
LOCK_PREFIX = "stockgame:ai_optimize"


def acquire_lock(name: str, ttl_seconds: int) -> bool:
    """Best-effort Redis lock so overlapping AI runs do not duplicate work."""
    try:
        import redis

        client = redis.Redis.from_url(
            os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        return bool(client.set(f"{LOCK_PREFIX}:{name}", str(time.time()), nx=True, ex=int(ttl_seconds)))
    except Exception as exc:  # Redis unavailable -> allow the run
        logger.debug("AI optimizer lock unavailable (%s); continuing unlocked.", exc)
        return True


def _strategy_key(bot) -> str:
    return str(getattr(bot, "strategy_type", "ema") or "ema").lower()


def _sizing(bot, df) -> tuple[float, float]:
    last_close = float(df["close"].iloc[-1]) if len(df) else 0.0
    if bot.order_qty:
        qty = float(bot.order_qty)
    elif (bot.symbol or "").upper() == "BTCUSDT":
        qty = 1.0
    else:
        qty = (float(bot.order_amount_usdt) / last_close) if last_close else 1.0
    qty = qty if qty > 0 else 1.0
    return qty, float(bot.fee_pct or 0.0)


def _simulate(bot, df, interval: str) -> Dict[str, Any]:
    strat = _strategy_key(bot)
    params = dict(bot.strategy_params or {})
    qty, fee_pct = _sizing(bot, df)
    last_close = float(df["close"].iloc[-1]) if len(df) else 0.0

    if strat == "renko":
        from trading.services.renko_strategy_service import RenkoStrategyService

        result = RenkoStrategyService.run_backtest(
            df,
            symbol=bot.symbol,
            renko_timeframe=str(params.get("renko_timeframe", "3min")),
            brick_multiplier=float(params.get("brick_multiplier", 2.0)),
            entry_bricks=max(1, int(params.get("entry_bricks", 2))),
            exit_bricks=max(1, int(params.get("exit_bricks", 2))),
            htf_vwap_timeframe=str(params.get("htf_vwap_timeframe", "15min")),
            htf_vwap_window=max(1, int(params.get("htf_vwap_window", 18))),
            entry_vwap_window=max(1, int(params.get("entry_vwap_window", 18))),
            tp_atr_mult=max(0.0, float(params.get("tp_atr_mult", 0.0))),
            sl_atr_mult=max(0.0, float(params.get("sl_atr_mult", 0.0))),
            breakeven_wait_min=max(0, int(params.get("breakeven_wait_min", 0))),
            breakeven_min_bricks=max(0.0, float(params.get("breakeven_min_bricks", 0.25))),
            stop_loss_bricks=max(0.0, float(params.get("stop_loss_bricks", 2.0))),
            profit_arm_bricks=max(0.0, float(params.get("profit_arm_bricks", 2.0))),
            profit_giveback_bricks=max(0.0, float(params.get("profit_giveback_bricks", 1.0))),
            max_entry_dist_bricks=max(0.0, float(params.get("max_entry_dist_bricks", 0.0))),
            qty=qty,
            fee_pct=fee_pct,
            chart_tail_n=300,
        )
    elif strat == "stddev":
        from trading.services.std_dev_strategy_service import StdDevStrategyService

        result = StdDevStrategyService.run_backtest(
            df,
            symbol=bot.symbol,
            deviation_factor=float(params.get("deviation_factor", 1.4)),
            chunk_size=max(1, int(params.get("chunk_size", 500))),
            rolling=bool(params.get("rolling", True)),
            min_degree=float(params.get("min_degree", 45.0)),
            use_slope=bool(params.get("use_slope", True)),
            slope_lookback=max(1, int(params.get("slope_lookback", 50))),
            entry_vwap_window=max(1, int(params.get("entry_vwap_window", 21))),
            exit_vwap_window=max(1, int(params.get("exit_vwap_window", 9))),
            entry_confirm_bars=max(0, min(5, int(params.get("entry_confirm_bars", 1)))),
            exit_confirm_bars=max(0, min(5, int(params.get("exit_confirm_bars", 1)))),
            exit_body_multiplier=max(0.1, float(params.get("exit_body_multiplier", 0.75))),
            htf_vwap_timeframe=str(params.get("htf_vwap_timeframe", "1h")),
            vwap_state_entry=bool(params.get("vwap_state_entry", False)),
            use_adx=bool(params.get("use_adx", False)),
            adx_threshold=float(params.get("adx_threshold", 20.0)),
            adx_period=int(params.get("adx_period", 14)),
            entry_buffer_sigma=float(params.get("entry_buffer_sigma", 0.0)),
            band_cross_sigma=float(params.get("band_cross_sigma", 0.0)),
            profit_lock_sigma=float(params.get("profit_lock_sigma", 1.25)),
            profit_lock_gap_sigma=float(params.get("profit_lock_gap_sigma", 0.75)),
            profit_arm_sigma=float(params.get("profit_arm_sigma", 1.2)),
            profit_giveback_sigma=float(params.get("profit_giveback_sigma", 0.25)),
            exit_trend_gate=max(0, min(4, int(params.get("exit_trend_gate", 0)))),
            stop_loss_sigma=float(params.get("stop_loss_sigma", 1.0)),
            trail_sigma=float(params.get("trail_sigma", 1.0)),
            slope_decay_deg=float(params.get("slope_decay_deg", 20.0)),
            slope_exit_mid_confirm=bool(params.get("slope_exit_mid_confirm", True)),
            qty=qty,
            fee_pct=fee_pct,
            chart_tail_n=len(df),
        )
    elif strat == "multi_timeframe":
        from trading.services.multi_timeframe_strategy_service import MultiTimeframeStrategyService

        allowed = set(MultiTimeframeStrategyService.DEFAULT_PARAMS)
        mtf = {k: v for k, v in (params or {}).items() if k in allowed}
        result = MultiTimeframeStrategyService.run_backtest(
            df, symbol=bot.symbol, qty=qty, fee_pct=fee_pct, **mtf
        )
    elif strat in ("vwap", "vwap_both"):
        from trading.services.vwap_strategy_service import VwapStrategyService

        result = VwapStrategyService.run_backtest(
            df,
            symbol=bot.symbol,
            vwap_window=max(2, int(params.get("vwap_window", 21))),
            deviation_factor=float(params.get("deviation_factor", 0.3)),
            takeprofit_pct=float(params.get("tp_pct", 1.0)) / 100.0,
            stoploss_pct=float(params.get("sl_pct", 0.3)) / 100.0,
            qty=qty,
            fee_pct=fee_pct,
            allow_short=(strat == "vwap_both"),
            chart_tail_n=len(df),
        )
    else:
        from trading.services.strategy_service import StrategyService

        result = StrategyService.run_backtest(
            df,
            symbol=bot.symbol,
            fast_period=max(1, int(params.get("fast_ema_period", bot.fast_ema_period))),
            slow_period=max(1, int(params.get("slow_ema_period", bot.slow_ema_period))),
            vslow_period=max(1, int(params.get("vslow_ema_period", bot.vslow_ema_period))),
            qty=qty,
            fee_pct=fee_pct,
            chart_tail_n=len(df),
        )

    result["chart"]["interval"] = interval
    result["sim_meta"] = {
        "symbol": bot.symbol,
        "interval": interval,
        "strategy": strat,
        "qty": qty,
        "fee_pct": fee_pct * 100.0,
        "candles": len(df),
        "last_price": last_close,
        "source": "backtest",
    }
    return result


def _apply_params(bot, changes: Dict[str, Any], additions: Dict[str, Any], removals: List[str]) -> Dict[str, Any]:
    strat = _strategy_key(bot)
    merged = {**(additions or {}), **(changes or {})}
    if strat == "ema":
        fields = {
            key: int(value)
            for key, value in merged.items()
            if key in ("fast_ema_period", "slow_ema_period", "vslow_ema_period")
        }
        if fields:
            for key, value in fields.items():
                setattr(bot, key, value)
            bot.save(update_fields=list(fields) + ["updated_at"])
        return fields

    effective = dict(bot.strategy_params or {})
    for key in removals or []:
        effective.pop(key, None)
    effective.update(changes or {})
    effective.update(additions or {})
    bot.strategy_params = effective
    bot.save(update_fields=["strategy_params", "updated_at"])
    return merged


def optimize_bot(
    bot: BotConfig,
    user_note: str = "",
    persist: bool = True,
    interval: Optional[str] = None,
) -> Dict[str, Any]:
    """Backtest, ask the AI coach, validate, and (optionally) save improved params."""
    iv = (interval or bot.interval or DEFAULT_INTERVAL).lower()
    client = BinanceService(allow_env_credentials=False, demo=False, testnet=False, market="futures")
    df = client.fetch_klines_history(symbol=bot.symbol, interval=iv, limit=HISTORY_LIMIT)
    df = df[~df.index.duplicated(keep="last")]
    if len(df) < 50:
        raise ValueError(f"Not enough candles for {bot.symbol} {iv} ({len(df)}).")

    sim_data = _simulate(bot, df, iv)
    qty, fee_pct = _sizing(bot, df)
    log = build_simulation_log(bot, sim_data, {}, [])
    report = analyze_simulation(bot, sim_data, log, [], user_note=user_note)

    suggestions = report.get("suggested_changes") or {}
    additions = report.get("parameters_to_add") or {}
    removals = report.get("parameters_to_remove") or []
    validation = validate_suggestions(
        bot,
        df,
        {},
        suggestions,
        additions,
        removals,
        qty,
        fee_pct,
    )
    improved = bool(validation.get("improved"))
    changes = validation.get("changes") or {} if improved else {}
    added = validation.get("additions") or {} if improved else {}
    removed = validation.get("removals") or [] if improved else []

    applied: Dict[str, Any] = {}
    if persist and improved and (changes or added or removed):
        try:
            applied = _apply_params(bot, changes, added, removed)
        except Exception as exc:
            logger.exception("Failed to apply AI params for bot %s: %s", bot.id, exc)

    try:
        stored_params = dict(bot.strategy_params or {})
        if _strategy_key(bot) == "ema":
            stored_params.update({
                "fast_ema_period": bot.fast_ema_period,
                "slow_ema_period": bot.slow_ema_period,
                "vslow_ema_period": bot.vslow_ema_period,
            })
        AIAnalysisLog.objects.create(
            bot_config=bot,
            symbol=bot.symbol,
            interval=iv,
            strategy_type=_strategy_key(bot),
            params=stored_params,
            suggestions=changes,
            additions=added,
            removals=removed,
            diagnosis=report.get("diagnosis") or "",
            mistakes=report.get("mistakes") or [],
            exit_analysis=report.get("exit_analysis") or "",
            expected_effect=report.get("expected_effect") or "",
            model=report.get("model") or "",
            before_summary=sim_data.get("summary") or {},
            after_summary=(validation or {}).get("after_summary") or sim_data.get("summary") or {},
            improved=improved,
            validated_tested=int((validation or {}).get("tested") or 0),
        )
    except Exception as exc:
        logger.warning("Could not store AI analysis for bot %s: %s", bot.id, exc)

    return {
        "bot_id": bot.id,
        "symbol": bot.symbol,
        "interval": iv,
        "improved": improved,
        "tested": int((validation or {}).get("tested") or 0),
        "changes": changes,
        "additions": added,
        "removals": removed,
        "applied": applied,
        "before": sim_data.get("summary") or {},
        "after": (validation or {}).get("after_summary") or {},
        "diagnosis": report.get("diagnosis") or "",
        "model": report.get("model") or "",
    }


def release_lock(name: str) -> None:
    try:
        import redis

        client = redis.Redis.from_url(os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"), socket_connect_timeout=2, socket_timeout=2)
        client.delete(f"{LOCK_PREFIX}:{name}")
    except Exception:
        pass


def lock_held(name: str) -> bool:
    try:
        import redis

        client = redis.Redis.from_url(os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"), socket_connect_timeout=2, socket_timeout=2)
        return bool(client.exists(f"{LOCK_PREFIX}:{name}"))
    except Exception:
        return False
