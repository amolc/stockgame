"""Strategy A — Multi-timeframe trend continuation.

Implements `strategy_name.md` §3: EMA(9/21/50) + ADX(14) + RSI(14) on the base
(5m) timeframe, with EMA(21/50) on the higher (15m) timeframe as context, ATR(14)
for stops, EMA cross / stop / max-hold exits. Completed bars only.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

DEFAULTS: Dict[str, Any] = {
    "ema_fast": 9,
    "ema_medium": 21,
    "ema_slow": 50,
    "adx_period": 14,
    "adx_threshold": 20.0,
    "rsi_period": 14,
    "rsi_long_low": 52.0,
    "rsi_long_high": 70.0,
    "rsi_short_low": 30.0,
    "rsi_short_high": 48.0,
    "atr_period": 14,
    "sl_atr_mult": 1.5,
    "trail_atr_mult": 2.0,
    "max_hold_bars": 24,
    "htf_timeframe": "15min",
    "htf_ema_fast": 21,
    "htf_ema_slow": 50,
}


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=max(1, int(span)), adjust=False).mean()


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    alpha = 1.0 / max(2, int(period))
    avg_gain = gain.ewm(alpha=alpha, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=alpha, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    tr = pd.concat([
        (high - low).abs(),
        (high - close.shift()).abs(),
        (low - close.shift()).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / max(2, int(period)), adjust=False, min_periods=period).mean()


def _adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    period = max(2, int(period))
    high, low, close = df["high"], df["low"], df["close"]
    up = high.diff()
    down = -low.diff()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = pd.concat([
        (high - low).abs(),
        (high - close.shift()).abs(),
        (low - close.shift()).abs(),
    ], axis=1).max(axis=1)
    alpha = 1.0 / period
    atr = tr.ewm(alpha=alpha, adjust=False, min_periods=period).mean()
    plus_di = 100.0 * pd.Series(plus_dm, index=df.index).ewm(alpha=alpha, adjust=False, min_periods=period).mean() / atr
    minus_di = 100.0 * pd.Series(minus_dm, index=df.index).ewm(alpha=alpha, adjust=False, min_periods=period).mean() / atr
    di_sum = (plus_di + minus_di).replace(0, np.nan)
    dx = 100.0 * (plus_di - minus_di).abs() / di_sum
    return dx.ewm(alpha=alpha, adjust=False, min_periods=period).mean().fillna(0.0)


class MultiTimeframeStrategyService:
    DEFAULT_PARAMS = DEFAULTS

    @classmethod
    def _prepare(cls, df: pd.DataFrame, params: Dict[str, Any]) -> pd.DataFrame:
        p = {**DEFAULTS, **(params or {})}
        out = df.copy()
        out["ema_fast"] = _ema(out["close"], int(p["ema_fast"]))
        out["ema_medium"] = _ema(out["close"], int(p["ema_medium"]))
        out["ema_slow"] = _ema(out["close"], int(p["ema_slow"]))
        out["adx"] = _adx(out, int(p["adx_period"]))
        out["rsi"] = _rsi(out["close"], int(p["rsi_period"]))
        out["atr"] = _atr(out, int(p["atr_period"]))

        # Higher-timeframe EMAs (context), mapped back to base candles.
        if isinstance(out.index, pd.DatetimeIndex):
            try:
                htf = out["close"].resample(str(p["htf_timeframe"])).last().dropna()
                hef = _ema(htf, int(p["htf_ema_fast"]))
                hes = _ema(htf, int(p["htf_ema_slow"]))
                out["htf_fast"] = hef.reindex(out.index, method="ffill")
                out["htf_slow"] = hes.reindex(out.index, method="ffill")
            except Exception:
                out["htf_fast"] = out["ema_medium"]
                out["htf_slow"] = out["ema_slow"]
        else:
            out["htf_fast"] = out["ema_medium"]
            out["htf_slow"] = out["ema_slow"]

        out["long_entry"] = (
            (out["ema_fast"] > out["ema_medium"]) & (out["ema_medium"] > out["ema_slow"])
            & (out["adx"] > float(p["adx_threshold"]))
            & (out["rsi"] >= float(p["rsi_long_low"])) & (out["rsi"] <= float(p["rsi_long_high"]))
            & (out["htf_fast"] > out["htf_slow"])
            & (out["close"] > out["ema_medium"])
        )
        out["short_entry"] = (
            (out["ema_fast"] < out["ema_medium"]) & (out["ema_medium"] < out["ema_slow"])
            & (out["adx"] > float(p["adx_threshold"]))
            & (out["rsi"] >= float(p["rsi_short_low"])) & (out["rsi"] <= float(p["rsi_short_high"]))
            & (out["htf_fast"] < out["htf_slow"])
            & (out["close"] < out["ema_medium"])
        )
        return out

    @classmethod
    def evaluate_latest_signal(
        cls,
        df: pd.DataFrame,
        open_side: Optional[str] = None,
        open_entry_price: Optional[float] = None,
        open_entry_time: Optional[Any] = None,
        open_stop_price: Optional[float] = None,
        open_best_price: Optional[float] = None,
        interval: Optional[str] = None,
        **params: Any,
    ) -> Dict[str, Any]:
        if len(df) < max(int(params.get("ema_slow", 50)) + 5, 60):
            return {"signal": "NONE", "reason": "Insufficient candles for multi-timeframe."}
        calc = cls._prepare(df, params)
        # Only completed candles (drop a forming last row if present).
        if interval and isinstance(calc.index, pd.DatetimeIndex):
            try:
                cutoff = pd.Timestamp.now(tz="UTC").floor(interval.replace("m", "min") if interval.endswith("m") else interval)
                closed = calc[calc.index < cutoff]
                if len(closed) >= 60:
                    calc = closed
            except Exception:
                pass
        row = calc.iloc[-2] if len(calc) >= 2 else calc.iloc[-1]
        p = {**DEFAULTS, **(params or {})}
        close_p = float(row["close"])
        ts = row.name
        reason = (
            f"MTF EMA{int(p['ema_fast'])}/{int(p['ema_medium'])}/{int(p['ema_slow'])} "
            f"ADX {float(row['adx']):.1f} RSI {float(row['rsi']):.1f} "
            f"HTF {'up' if float(row['htf_fast']) > float(row['htf_slow']) else 'down'}"
        )

        if open_side in ("LONG", "SHORT"):
            # Replay exits over closed candles since entry.
            state = {"entry": open_entry_price, "stop": open_stop_price,
                     "best": open_best_price if open_best_price is not None else open_entry_price,
                     "bars": 0}
            hist = calc[calc.index > open_entry_time] if (open_entry_time is not None and isinstance(calc.index, pd.DatetimeIndex)) else calc.iloc[-1:]
            exit_sig, exit_reason, exit_price = None, "", None
            for _, hrow in hist.iterrows():
                sig, rsn, px = cls._step_exit(open_side, hrow, state, p)
                if sig:
                    exit_sig, exit_reason, exit_price = sig, rsn, px
                    ts = hrow.name
                    break
            if exit_sig:
                return {"signal": exit_sig, "reason": exit_reason, "price": exit_price,
                        "timestamp": ts, "active_price": close_p, "fast_ema": float(row["ema_fast"]),
                        "slow_ema": float(row["ema_medium"]), "is_intrabar_exit": False, "target_distance": None}
            return {"signal": "NONE", "reason": f"Holding {open_side} · {reason}", "price": close_p,
                    "timestamp": row.name, "active_price": close_p, "fast_ema": float(row["ema_fast"]),
                    "slow_ema": float(row["ema_medium"])}

        if bool(row["long_entry"]):
            return cls._entry_signal("BUY", close_p, row, ts, p, reason)
        if bool(row["short_entry"]):
            return cls._entry_signal("SELL", close_p, row, ts, p, reason)
        return {"signal": "NONE", "reason": reason, "price": close_p, "timestamp": row.name,
                "active_price": close_p, "fast_ema": float(row["ema_fast"]), "slow_ema": float(row["ema_medium"])}

    @staticmethod
    def _entry_signal(signal, close_p, row, ts, p, reason):
        atr = float(row.get("atr") or 0.0)
        stop_dist = float(p["sl_atr_mult"]) * atr if atr > 0 else None
        return {
            "signal": signal,
            "reason": f"{reason} · {'LONG' if signal == 'BUY' else 'SHORT'} breakout",
            "price": close_p,
            "timestamp": ts,
            "active_price": close_p,
            "fast_ema": float(row["ema_fast"]),
            "slow_ema": float(row["ema_medium"]),
            "stop_distance": abs(stop_dist) if stop_dist else None,
            "target_distance": None,
            "is_intrabar_exit": False,
        }

    @staticmethod
    def _step_exit(side, row, state, p):
        close_p = float(row["close"])
        atr = float(row.get("atr") or 0.0)
        entry = state.get("entry")
        if entry is None:
            state["entry"] = close_p
            entry = close_p
        state["bars"] = int(state.get("bars", 0)) + 1
        is_long = side == "LONG"

        best = state.get("best") or entry
        best = max(best, close_p) if is_long else min(best, close_p)
        state["best"] = best

        stop = state.get("stop")
        if stop is None and atr > 0:
            stop = entry - float(p["sl_atr_mult"]) * atr if is_long else entry + float(p["sl_atr_mult"]) * atr
            state["stop"] = stop
        # Trailing stop from best favourable price.
        if atr > 0:
            trail = best - float(p["trail_atr_mult"]) * atr if is_long else best + float(p["trail_atr_mult"]) * atr
            stop = max(stop, trail) if is_long else min(stop, trail)
            state["stop"] = stop
        if stop is not None:
            if is_long and close_p <= stop:
                return ("BUYCLOSE", f"MTF stop/trail hit @ ${close_p:,.2f}", close_p)
            if (not is_long) and close_p >= stop:
                return ("SELLCLOSE", f"MTF stop/trail hit @ ${close_p:,.2f}", close_p)
        # EMA9/21 opposite cross.
        ema_f, ema_m = float(row["ema_fast"]), float(row["ema_medium"])
        if is_long and ema_f < ema_m:
            return ("BUYCLOSE", f"MTF EMA cross down @ ${close_p:,.2f}", close_p)
        if (not is_long) and ema_f > ema_m:
            return ("SELLCLOSE", f"MTF EMA cross up @ ${close_p:,.2f}", close_p)
        if state["bars"] >= int(p["max_hold_bars"]):
            return ("BUYCLOSE" if is_long else "SELLCLOSE", f"MTF max hold {p['max_hold_bars']} bars", close_p)
        return (None, "", None)

    @classmethod
    def run_backtest(cls, df: pd.DataFrame, symbol: str = "", qty: float = 1.0, fee_pct: float = 0.0005, **params: Any) -> Dict[str, Any]:
        p = {**DEFAULTS, **(params or {})}
        calc = cls._prepare(df, p)
        open_pos = None
        trades = []
        signals = []
        cum = 0.0
        peak = 0.0
        mdd = 0.0
        seq = 0
        for i in range(1, len(calc)):
            row = calc.iloc[i]
            ts = row.name
            ts_iso = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
            close_p = float(row["close"])
            if open_pos is not None:
                sig, rsn, _ = cls._step_exit(open_pos["side"], row, open_pos["state"], p)
                if sig:
                    entry = open_pos["entry_price"]
                    gross = (close_p - entry) * qty if open_pos["side"] == "LONG" else (entry - close_p) * qty
                    fees = (entry + close_p) * qty * fee_pct
                    net = gross - fees
                    cum += net
                    peak = max(peak, cum)
                    mdd = max(mdd, peak - cum)
                    _cost = qty * entry
                    open_pos.update({"status": "CLOSED", "exit_time": ts_iso, "exit_price": round(close_p, 6),
                                     "pnl": round(net, 2), "is_win": net > 0, "exit_reason": rsn,
                                     "quantity": qty, "cost": _cost,
                                     "pnl_pct": round(net / _cost * 100.0, 2) if _cost else 0.0})
                    trades.append(open_pos)
                    signals.append({"time": ts_iso, "signal": sig, "price": close_p, "reason": rsn, "pnl": round(net, 2)})
                    open_pos = None
            if open_pos is None:
                if bool(row["long_entry"]):
                    seq += 1
                    open_pos = {"id": seq, "side": "LONG", "status": "OPEN", "entry_time": ts_iso,
                                "entry_price": round(close_p, 6), "qty": qty, "quantity": qty, "cost": qty * close_p,
                                "state": {"entry": close_p, "bars": 0}}
                    signals.append({"time": ts_iso, "signal": "BUY", "price": close_p, "reason": "MTF long entry"})
                elif bool(row["short_entry"]):
                    seq += 1
                    open_pos = {"id": seq, "side": "SHORT", "status": "OPEN", "entry_time": ts_iso,
                                "entry_price": round(close_p, 6), "qty": qty, "quantity": qty, "cost": qty * close_p,
                                "state": {"entry": close_p, "bars": 0}}
                    signals.append({"time": ts_iso, "signal": "SELL", "price": close_p, "reason": "MTF short entry"})
        if open_pos is not None:
            trades.append(open_pos)
        closed = [t for t in trades if t["status"] == "CLOSED"]
        wins = sum(1 for t in closed if t["is_win"])
        losses = len(closed) - wins
        return {
            "summary": {
                "total_trades": len(closed),
                "open_trades": 1 if open_pos is not None else 0,
                "wins": wins,
                "losses": losses,
                "win_rate": round(wins / len(closed) * 100.0, 1) if closed else 0.0,
                "net_pnl": round(cum, 2),
                "max_drawdown": round(mdd, 2),
                "signals_generated": len(signals),
                "qty": qty,
            },
            "recent_trades": list(reversed(trades)),
            "recent_signals": list(reversed(signals)),
        }
