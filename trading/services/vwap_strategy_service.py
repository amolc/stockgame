"""
VWAP Spread + Gaussian-Smoothed Extrema + Linear Regression Band Strategy.
Ported from the user's legacy Vwapstrategy (pure NumPy/Pandas, no SciPy/tvDatafeed).
"""

from typing import Any, Dict, List, Optional
import math
import numpy as np
import pandas as pd

from trading.services.heikin_ashi import to_heikin_ashi


class VwapStrategyService:
    """Implements the VWAP Spread & Linear Regression StdDev strategy."""

    @staticmethod
    def _gaussian_filter1d(values: np.ndarray, sigma: float = 4.0) -> np.ndarray:
        """Pure-NumPy 1D Gaussian filter matching scipy.ndimage.gaussian_filter1d."""
        arr = np.asarray(values, dtype=float)
        if len(arr) == 0 or sigma <= 0:
            return arr.copy()
        radius = int(4.0 * sigma + 0.5)
        if radius < 1:
            return arr.copy()
        x = np.arange(-radius, radius + 1, dtype=float)
        kernel = np.exp(-0.5 * (x / sigma) ** 2)
        kernel /= kernel.sum()
        # Handle any leading NaNs from rolling VWAP before smoothing
        valid_mask = ~np.isnan(arr)
        if not valid_mask.any():
            return arr.copy()
        filled = pd.Series(arr).bfill().ffill().to_numpy(dtype=float)
        padded = np.pad(filled, radius, mode="reflect")
        smoothed = np.convolve(padded, kernel, mode="valid")
        smoothed[~valid_mask] = np.nan
        return smoothed

    @staticmethod
    def _local_extrema(values: np.ndarray, order: int = 3, mode: str = "min") -> np.ndarray:
        """Return array with local min/max values at extrema indices and NaN elsewhere."""
        n = len(values)
        out = np.full(n, np.nan, dtype=float)
        for i in range(n):
            v = values[i]
            if np.isnan(v):
                continue
            lo = max(0, i - order)
            hi = min(n, i + order + 1)
            window = values[lo:hi]
            if np.isnan(window).any():
                continue
            if mode == "min" and np.all(v <= window):
                out[i] = v
            elif mode == "max" and np.all(v >= window):
                out[i] = v
        return out

    @classmethod
    def prepare_dataframe(
        cls,
        df: pd.DataFrame,
        vwap_window: int = 21,
        gaussian_sigma: float = 4.0,
        extrema_order: int = 3,
        deviation_factor: float = 0.3,
    ) -> pd.DataFrame:
        """Compute VWAP, Gaussian-smoothed spread, cmin/cmax, and regression bands."""
        out = df.copy()
        out["price"] = (out["high"] + out["low"] + out["close"] + out["open"]) / 4.0
        cum_vol = out["volume"].rolling(window=vwap_window).sum()
        cum_vwap = (out["price"] * out["volume"]).rolling(window=vwap_window).sum()
        out["vwap"] = np.where(cum_vol > 0, cum_vwap / cum_vol, np.nan)
        out["spread"] = out["close"] - out["vwap"]
        out["smooth_spread"] = cls._gaussian_filter1d(out["spread"].to_numpy(), sigma=gaussian_sigma)

        out["crossover_bottomup0"] = np.where(
            (out["smooth_spread"] > 0) & (out["smooth_spread"].shift(1) < 0), 1, 0
        )
        out["crossover_updown0"] = np.where(
            (out["smooth_spread"] < 0) & (out["smooth_spread"].shift(1) > 0), 1, 0
        )

        smooth_vals = out["smooth_spread"].to_numpy()
        out["cmin"] = cls._local_extrema(smooth_vals, order=extrema_order, mode="min")
        out["cmax"] = cls._local_extrema(smooth_vals, order=extrema_order, mode="max")

        n = len(out)
        nums = np.arange(n, dtype=float) + 1.0
        out["number"] = nums
        if n >= 2:
            slope, intercept = np.polyfit(nums, out["close"].to_numpy(dtype=float), 1)
        else:
            slope, intercept = 0.0, float(out["close"].iloc[0]) if n == 1 else 0.0

        deviation = float(out["close"].std()) * float(deviation_factor) if n > 1 else 0.0
        middle = intercept + slope * nums
        out["middle"] = middle
        out["upper"] = middle + deviation
        out["lower"] = middle - deviation
        out["uppertwo"] = middle + deviation * 2.0
        out["lowertwo"] = middle - deviation * 2.0
        out["upperthree"] = middle + deviation * 3.0
        out["lowerthree"] = middle - deviation * 3.0
        out["degree"] = slope * (180.0 / math.pi) * 10.0

        out["buy_signal"] = np.where((out["cmin"] < 0) & (out["close"] < out["lower"]), out["close"], np.nan)
        out["sell_signal"] = np.where((out["cmax"] > 0) & (out["close"] > out["upper"]), out["close"], np.nan)
        return out

    @classmethod
    def evaluate_latest_signal(
        cls,
        df: pd.DataFrame,
        vwap_window: int = 21,
        deviation_factor: float = 0.3,
        takeprofit_pct: float = 0.01,
        stoploss_pct: float = 0.003,
        allow_short: bool = False,
        open_side: Optional[str] = None,
        open_entry_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Evaluate the latest fully closed candle (row -2) for VWAP Spread."""
        if len(df) < vwap_window + 10:
            return {"signal": "NONE", "reason": "Insufficient data"}
        df_calc = cls.prepare_dataframe(to_heikin_ashi(df), vwap_window=vwap_window, deviation_factor=deviation_factor)
        row = df_calc.iloc[-2]
        close_p = float(row["close"])
        vwap_v = float(row["vwap"]) if not pd.isna(row["vwap"]) else close_p
        mid_v = float(row["middle"])
        signal = "NONE"
        reason = f"Holding ({open_side or 'FLAT'}): Close ${close_p:,.2f} | VWAP ${vwap_v:,.2f}"

        if open_side == "LONG" and open_entry_price is not None:
            tp = open_entry_price * (1.0 + takeprofit_pct)
            sl = open_entry_price * (1.0 - stoploss_pct)
            if close_p > tp:
                signal = "BUYCLOSE"
                reason = f"VWAP TakeProfit: Close (${close_p:,.2f}) > TP (${tp:,.2f})"
            elif close_p < sl:
                signal = "BUYCLOSE"
                reason = f"VWAP Stoploss: Close (${close_p:,.2f}) < SL (${sl:,.2f})"
        elif open_side == "SHORT" and open_entry_price is not None:
            tp = open_entry_price * (1.0 - takeprofit_pct)
            sl = open_entry_price * (1.0 + stoploss_pct)
            if close_p < tp:
                signal = "SELLCLOSE"
                reason = f"VWAP TakeProfit: Close (${close_p:,.2f}) < TP (${tp:,.2f})"
            elif close_p > sl:
                signal = "SELLCLOSE"
                reason = f"VWAP Stoploss: Close (${close_p:,.2f}) > SL (${sl:,.2f})"
        elif open_side is None:
            if not pd.isna(row["buy_signal"]):
                signal = "BUY"
                reason = f"VWAP BUY: cmin < 0 & Close (${close_p:,.2f}) < Lower (${float(row['lower']):,.2f})"
            elif allow_short and not pd.isna(row["sell_signal"]):
                signal = "SELL"
                reason = f"VWAP SELL: cmax > 0 & Close (${close_p:,.2f}) > Upper (${float(row['upper']):,.2f})"

        return {
            "signal": signal,
            "reason": reason,
            "timestamp": row.name,
            "price": close_p,
            "fast_ema": vwap_v,
            "slow_ema": mid_v,
            "active_price": float(df_calc.iloc[-1]["close"]),
        }

    @classmethod
    def run_backtest(
        cls,
        df: pd.DataFrame,
        symbol: str = "BTCUSDT",
        vwap_window: int = 21,
        deviation_factor: float = 0.3,
        takeprofit_pct: float = 0.01,
        stoploss_pct: float = 0.003,
        qty: float = 1.0,
        fee_pct: float = 0.001,
        allow_short: bool = False,
        chart_tail_n: int = 240,
    ) -> Dict[str, Any]:
        """Run a backtest of the VWAP Spread strategy with TP/SL exits."""
        if len(df) < vwap_window + 10:
            raise ValueError(f"Need at least {vwap_window + 10} candles to run VWAP backtest.")

        df_calc = cls.prepare_dataframe(
            to_heikin_ashi(df),
            vwap_window=vwap_window,
            deviation_factor=deviation_factor,
        )

        open_pos: Optional[Dict[str, Any]] = None
        trades: List[Dict[str, Any]] = []
        signals: List[Dict[str, Any]] = []
        cum_pnl = 0.0
        peak_pnl = 0.0
        max_dd = 0.0
        trade_seq = 0

        for i in range(vwap_window, len(df_calc)):
            row = df_calc.iloc[i]
            close_p = float(row["close"])
            ts = row.name

            if open_pos is None:
                if not pd.isna(row["buy_signal"]):
                    trade_seq += 1
                    tp = close_p * (1.0 + takeprofit_pct)
                    sl = close_p * (1.0 - stoploss_pct)
                    reason = (
                        f"VWAP BUY: cmin ({float(row['cmin']):.2f}) < 0 & "
                        f"Close (${close_p:,.2f}) < Lower (${float(row['lower']):,.2f}) | "
                        f"TP ${tp:,.2f} / SL ${sl:,.2f}"
                    )
                    open_pos = {
                        "id": trade_seq,
                        "symbol": symbol,
                        "side": "LONG",
                        "entry_time": ts.isoformat(),
                        "entry_price": close_p,
                        "quantity": qty,
                        "cost": qty * close_p,
                        "entry_fee": qty * close_p * fee_pct,
                        "tp": tp,
                        "sl": sl,
                        "notes": reason,
                    }
                    signals.append({
                        "account_name": "Backtest",
                        "timestamp": ts.isoformat(),
                        "symbol": symbol,
                        "signal": "BUY",
                        "price": close_p,
                        "executed": True,
                        "message": reason,
                    })
                elif allow_short and not pd.isna(row["sell_signal"]):
                    trade_seq += 1
                    tp = close_p * (1.0 - takeprofit_pct)
                    sl = close_p * (1.0 + stoploss_pct)
                    reason = (
                        f"VWAP SELL: cmax ({float(row['cmax']):.2f}) > 0 & "
                        f"Close (${close_p:,.2f}) > Upper (${float(row['upper']):,.2f}) | "
                        f"TP ${tp:,.2f} / SL ${sl:,.2f}"
                    )
                    open_pos = {
                        "id": trade_seq,
                        "symbol": symbol,
                        "side": "SHORT",
                        "entry_time": ts.isoformat(),
                        "entry_price": close_p,
                        "quantity": qty,
                        "cost": qty * close_p,
                        "entry_fee": qty * close_p * fee_pct,
                        "tp": tp,
                        "sl": sl,
                        "notes": reason,
                    }
                    signals.append({
                        "account_name": "Backtest",
                        "timestamp": ts.isoformat(),
                        "symbol": symbol,
                        "signal": "SELL",
                        "price": close_p,
                        "executed": True,
                        "message": reason,
                    })
            else:
                exit_sig = None
                exit_reason = ""
                if open_pos["side"] == "LONG":
                    if close_p > open_pos["tp"]:
                        exit_sig = "BUYCLOSE"
                        exit_reason = f"VWAP TakeProfit: Close (${close_p:,.2f}) > TP (${open_pos['tp']:,.2f})"
                    elif close_p < open_pos["sl"]:
                        exit_sig = "BUYCLOSE"
                        exit_reason = f"VWAP Stoploss: Close (${close_p:,.2f}) < SL (${open_pos['sl']:,.2f})"
                else:
                    if close_p < open_pos["tp"]:
                        exit_sig = "SELLCLOSE"
                        exit_reason = f"VWAP TakeProfit: Close (${close_p:,.2f}) < TP (${open_pos['tp']:,.2f})"
                    elif close_p > open_pos["sl"]:
                        exit_sig = "SELLCLOSE"
                        exit_reason = f"VWAP Stoploss: Close (${close_p:,.2f}) > SL (${open_pos['sl']:,.2f})"

                if exit_sig is not None:
                    exit_fee = qty * close_p * fee_pct
                    gross = (
                        (close_p - open_pos["entry_price"]) * qty
                        if open_pos["side"] == "LONG"
                        else (open_pos["entry_price"] - close_p) * qty
                    )
                    net_pnl = gross - open_pos["entry_fee"] - exit_fee
                    pnl_pct = (net_pnl / open_pos["cost"] * 100.0) if open_pos["cost"] else 0.0
                    cum_pnl += net_pnl
                    peak_pnl = max(peak_pnl, cum_pnl)
                    max_dd = max(max_dd, peak_pnl - cum_pnl)
                    outcome_tag = "WIN" if net_pnl > 0 else "STOPLOSS"
                    tagged_exit = f"[{outcome_tag} | ${net_pnl:+,.2f}] {exit_reason}"
                    trades.append({
                        "id": open_pos["id"],
                        "account_name": "Backtest",
                        "symbol": symbol,
                        "status": "CLOSED",
                        "side": open_pos["side"],
                        "entry_price": open_pos["entry_price"],
                        "exit_price": close_p,
                        "quantity": qty,
                        "pnl": round(net_pnl, 2),
                        "pnl_pct": round(pnl_pct, 2),
                        "is_win": net_pnl > 0,
                        "entry_time": open_pos["entry_time"],
                        "exit_time": ts.isoformat(),
                        "notes": f"{open_pos['notes']} | {tagged_exit}",
                    })
                    signals.append({
                        "account_name": "Backtest",
                        "timestamp": ts.isoformat(),
                        "symbol": symbol,
                        "signal": exit_sig,
                        "price": close_p,
                        "executed": True,
                        "message": tagged_exit,
                    })
                    open_pos = None

        if open_pos is not None:
            trades.append({
                "id": open_pos["id"],
                "account_name": "Backtest",
                "symbol": symbol,
                "status": "OPEN",
                "side": open_pos["side"],
                "entry_price": open_pos["entry_price"],
                "exit_price": None,
                "quantity": qty,
                "pnl": None,
                "pnl_pct": None,
                "is_win": False,
                "entry_time": open_pos["entry_time"],
                "exit_time": None,
                "notes": open_pos["notes"],
            })

        closed_trades = [t for t in trades if t["status"] == "CLOSED"]
        wins = sum(1 for t in closed_trades if t["is_win"])
        losses = len(closed_trades) - wins
        win_rate = round((wins / len(closed_trades) * 100.0), 1) if closed_trades else 0.0

        chart_df = df_calc.tail(chart_tail_n)
        return {
            "summary": {
                "candles_tested": len(df_calc) - vwap_window,
                "total_trades": len(closed_trades),
                "open_trades": 1 if open_pos is not None else 0,
                "wins": wins,
                "losses": losses,
                "win_rate": win_rate,
                "net_pnl": round(cum_pnl, 2),
                "max_drawdown": round(max_dd, 2),
                "signals_generated": len(signals),
            },
            "chart": {
                "bot_id": 0,
                "strategy": "vwap",
                "account_name": "Backtest (VWAP)",
                "market": "futures",
                "symbol": symbol,
                "interval": "",
                "fast_period": vwap_window,
                "slow_period": vwap_window,
                "vslow_period": vwap_window,
                "timestamps": [ts.isoformat() for ts in chart_df.index],
                "unix_times": [int(ts.timestamp()) for ts in chart_df.index],
                "open": [float(v) for v in chart_df["open"]],
                "high": [float(v) for v in chart_df["high"]],
                "low": [float(v) for v in chart_df["low"]],
                "close": [float(v) for v in chart_df["close"]],
                "fast_ema": [float(v) if not pd.isna(v) else float(c) for v, c in zip(chart_df["vwap"], chart_df["close"])],
                "slow_ema": [float(v) for v in chart_df["middle"]],
                "vslow_ema": [float(v) for v in chart_df["lower"]],
                "vwap_upper": [float(v) for v in chart_df["upper"]],
                "vwap_spread": [float(v) if not pd.isna(v) else 0.0 for v in chart_df["spread"]],
                "vwap_smooth_spread": [float(v) if not pd.isna(v) else 0.0 for v in chart_df["smooth_spread"]],
                "vwap_cmin": [float(v) if not pd.isna(v) else None for v in chart_df["cmin"]],
                "vwap_cmax": [float(v) if not pd.isna(v) else None for v in chart_df["cmax"]],
                "trade_markers": [
                    {
                        "id": tr["id"],
                        "side": tr["side"],
                        "entry_time": tr["entry_time"],
                        "entry_price": tr["entry_price"],
                        "exit_time": tr["exit_time"],
                        "exit_price": tr["exit_price"],
                    }
                    for tr in trades
                ],
            },
            "recent_trades": list(reversed(trades)),
            "recent_signals": list(reversed(signals)),
        }
