"""Volatility-scaled stop helpers.

A stop should sit a fraction of a typical day's travel away from entry so that
normal intraday noise cannot close a trade prematurely. We use the Daily ATR(14)
in price points as the per-symbol volatility unit and derive:

    stop_distance = VOL_STOP_K * DailyATR

The distance is cached briefly (memory + Redis) because it only needs to change
slowly and fetching daily klines every cycle would waste REST budget.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_K = 0.6
CACHE_PREFIX = "stockgame:vol:datr"
CACHE_TTL_SECONDS = 1800
_PERIOD = 14

_MEM: dict[str, tuple[float, float]] = {}


def stop_k() -> float:
    """Volatility multiple (fraction of a daily ATR) used for the stop distance."""
    try:
        return max(0.1, float(os.getenv("VOL_STOP_K", str(DEFAULT_K))))
    except (TypeError, ValueError):
        return DEFAULT_K


def _redis():
    try:
        import redis

        return redis.Redis.from_url(
            os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
    except Exception:
        return None


def daily_atr_points(symbol: str, binance=None, period: int = _PERIOD) -> Optional[float]:
    """Return Daily ATR(period) in price points for ``symbol`` (cached)."""
    sym = (symbol or "").upper()
    if not sym:
        return None

    now = time.monotonic()
    mem = _MEM.get(sym)
    if mem and mem[0] > 0 and (now - mem[1]) < CACHE_TTL_SECONDS:
        return mem[0]

    r = _redis()
    if r is not None:
        try:
            cached = r.get(f"{CACHE_PREFIX}:{sym}")
            if cached is not None:
                val = float(cached)
                _MEM[sym] = (val, now)
                return val
        except Exception:
            pass

    if binance is None:
        try:
            from trading.services.binance_service import BinanceService

            binance = BinanceService(
                allow_env_credentials=False, demo=False, testnet=False, market="futures"
            )
        except Exception as exc:
            logger.debug("daily ATR client build failed for %s: %s", sym, exc)
            return mem[0] if mem else None

    try:
        if getattr(binance, "market", "futures") == "futures":
            raw = binance.client.futures_klines(symbol=sym, interval="1d", limit=period + 1)
        else:
            raw = binance.client.get_klines(symbol=sym, interval="1d", limit=period + 1)
    except Exception as exc:
        logger.debug("daily ATR fetch failed for %s: %s", sym, exc)
        return mem[0] if mem else None

    rows = [row for row in raw if row]
    if len(rows) < 2:
        return mem[0] if mem else None

    highs = [float(row[2]) for row in rows]
    lows = [float(row[3]) for row in rows]
    closes = [float(row[4]) for row in rows]
    trs = []
    for i in range(1, len(rows)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    window = trs[-max(1, int(period)):]
    atr = sum(window) / len(window) if window else 0.0
    if atr <= 0:
        return mem[0] if mem else None

    _MEM[sym] = (atr, now)
    if r is not None:
        try:
            r.setex(f"{CACHE_PREFIX}:{sym}", CACHE_TTL_SECONDS, str(atr))
        except Exception:
            pass
    return atr


def vol_stop_distance(symbol: str, binance=None, k: Optional[float] = None) -> Optional[float]:
    """Stop distance in price points = k * DailyATR (k defaults to VOL_STOP_K)."""
    atr = daily_atr_points(symbol, binance=binance)
    if not atr or atr <= 0:
        return None
    mult = stop_k() if k is None else float(k)
    return mult * atr


def stop_price_for(entry_price: float, side: str, distance: float) -> Optional[float]:
    """Convert a stop distance into an absolute stop price for the given side."""
    if not entry_price or not distance or distance <= 0:
        return None
    if side == "LONG":
        return max(0.0, float(entry_price) - float(distance))
    return float(entry_price) + float(distance)


_MEM_MOVE: dict[str, tuple[float, float]] = {}


def daily_move_pct(symbol: str, days: int = 5, binance=None) -> Optional[float]:
    """Average absolute daily change (%) over the last ``days`` daily candles."""
    sym = (symbol or "").upper()
    if not sym:
        return None
    key = f"{sym}:mv{days}"
    now = time.monotonic()
    mem = _MEM_MOVE.get(key)
    if mem and (now - mem[1]) < CACHE_TTL_SECONDS:
        return mem[0]

    r = _redis()
    if r is not None:
        try:
            cached = r.get(f"stockgame:vol:move:{key}")
            if cached is not None:
                val = float(cached)
                _MEM_MOVE[key] = (val, now)
                return val
        except Exception:
            pass

    if binance is None:
        try:
            from trading.services.binance_service import BinanceService

            binance = BinanceService(
                allow_env_credentials=False, demo=False, testnet=False, market="futures"
            )
        except Exception:
            return mem[0] if mem else None
    try:
        if getattr(binance, "market", "futures") == "futures":
            raw = binance.client.futures_klines(symbol=sym, interval="1d", limit=int(days) + 1)
        else:
            raw = binance.client.get_klines(symbol=sym, interval="1d", limit=int(days) + 1)
    except Exception as exc:
        logger.debug("daily move fetch failed for %s: %s", sym, exc)
        return mem[0] if mem else None

    closes = [float(row[4]) for row in raw if row]
    if len(closes) < 2:
        return mem[0] if mem else None
    rets = []
    for i in range(1, len(closes)):
        if closes[i - 1]:
            rets.append(abs((closes[i] - closes[i - 1]) / closes[i - 1]) * 100.0)
    rets = rets[-max(1, int(days)):]
    val = sum(rets) / len(rets) if rets else 0.0
    if val <= 0:
        return mem[0] if mem else None
    _MEM_MOVE[key] = (val, now)
    if r is not None:
        try:
            r.setex(f"stockgame:vol:move:{key}", CACHE_TTL_SECONDS, str(val))
        except Exception:
            pass
    return val


_MEM_MOVEPTS: dict[str, tuple[float, float]] = {}


def daily_move_points(symbol: str, days: int = 5, binance=None) -> Optional[float]:
    """Average absolute daily price move in POINTS over the last ``days`` days."""
    sym = (symbol or "").upper()
    if not sym:
        return None
    key = f"{sym}:pt{days}"
    now = time.monotonic()
    mem = _MEM_MOVEPTS.get(key)
    if mem and (now - mem[1]) < CACHE_TTL_SECONDS:
        return mem[0]
    r = _redis()
    if r is not None:
        try:
            cached = r.get(f"stockgame:vol:movepts:{key}")
            if cached is not None:
                val = float(cached)
                _MEM_MOVEPTS[key] = (val, now)
                return val
        except Exception:
            pass
    if binance is None:
        try:
            from trading.services.binance_service import BinanceService

            binance = BinanceService(allow_env_credentials=False, demo=False, testnet=False, market="futures")
        except Exception:
            return mem[0] if mem else None
    try:
        if getattr(binance, "market", "futures") == "futures":
            raw = binance.client.futures_klines(symbol=sym, interval="1d", limit=int(days) + 1)
        else:
            raw = binance.client.get_klines(symbol=sym, interval="1d", limit=int(days) + 1)
    except Exception as exc:
        logger.debug("daily move pts fetch failed for %s: %s", sym, exc)
        return mem[0] if mem else None
    closes = [float(row[4]) for row in raw if row]
    if len(closes) < 2:
        return mem[0] if mem else None
    moves = [abs(closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    moves = moves[-max(1, int(days)):]
    val = sum(moves) / len(moves) if moves else 0.0
    if val <= 0:
        return mem[0] if mem else None
    _MEM_MOVEPTS[key] = (val, now)
    if r is not None:
        try:
            r.setex(f"stockgame:vol:movepts:{key}", CACHE_TTL_SECONDS, str(val))
        except Exception:
            pass
    return val
