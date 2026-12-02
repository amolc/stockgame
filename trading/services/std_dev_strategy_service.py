"""
Standard Deviation Linear Regression Channel Strategy.
Ported from the user's legacy StandardDeviation class (pure NumPy/Pandas).
"""

from typing import Any, Dict, List, Optional
import math
import numpy as np
import pandas as pd


class StdDevStrategyService:
    """Implements the chunked Linear Regression ±1σ/±2σ/±3σ channel strategy."""

    @staticmethod
    def _compute_chunk(chunk_df: pd.DataFrame, deviation_factor: float) -> pd.DataFrame:
        """Fit VWAP-based std-dev bands (±1σ/±2σ/±3σ) and VWAP slope on a single chunk."""
        out = chunk_df.copy()
        n = len(out)
        nums = np.arange(n, dtype=float) + 1.0
        out["number"] = nums

        vwap_vals = out["vwap"].to_numpy(dtype=float) if "vwap" in out.columns else out["close"].to_numpy(dtype=float)
        spread = out["close"].to_numpy(dtype=float) - vwap_vals
        if n >= 2:
            slope, _ = np.polyfit(nums, vwap_vals, 1)
            deviation = float(pd.Series(spread).std(ddof=1)) * float(deviation_factor)
        else:
            slope = 0.0
            deviation = 0.0

        out["middle"] = vwap_vals
        out["upper"] = vwap_vals + deviation
        out["lower"] = vwap_vals - deviation
        out["uppertwo"] = vwap_vals + deviation * 2.0
        out["lowertwo"] = vwap_vals - deviation * 2.0
        out["upperthree"] = vwap_vals + deviation * 3.0
        out["lowerthree"] = vwap_vals - deviation * 3.0
        out["upperfour"] = vwap_vals + deviation * 4.0
        out["lowerfour"] = vwap_vals - deviation * 4.0
        out["deviation"] = deviation
        mean_y = float(vwap_vals.mean()) if n > 0 else 0.0
        norm_slope = (slope / mean_y) * 10000.0 if mean_y > 0 else 0.0
        out["degree"] = math.degrees(math.atan(norm_slope))
        out["slope"] = "negative" if (slope * 1000.0) < 0 else "positive"
        out["deviationfactor"] = float(deviation_factor)
        return out

    @classmethod
    def prepare_dataframe(
        cls,
        df: pd.DataFrame,
        deviation_factor: float = 0.7,
        chunk_size: int = 500,
        vwap_window: int = 21,
        rolling: bool = True,
        min_degree: float = 20.0,
        use_slope: bool = True,
    ) -> pd.DataFrame:
        """Compute rolling or static regression bands (±1σ/±2σ/±3σ), rolling VWAP, and open/close crossovers."""
        n = len(df)
        if n == 0:
            return df.copy()

        out = df.copy()
        # Compute rolling VWAP first so standard deviation bands are centered on VWAP
        typ_price = (out["high"] + out["low"] + out["close"] + out["open"]) / 4.0
        cum_vol = out["volume"].rolling(window=vwap_window, min_periods=1).sum()
        cum_pv = (typ_price * out["volume"]).rolling(window=vwap_window, min_periods=1).sum()
        out["vwap"] = np.where(cum_vol > 0, cum_pv / cum_vol, out["close"])

        if rolling:
            closes = out["close"].to_numpy(dtype=float)
            vwap_arr = out["vwap"].to_numpy(dtype=float)
            spread_arr = closes - vwap_arr

            dev_arr = np.zeros(n, dtype=float)
            degree_arr = np.zeros(n, dtype=float)
            slope_arr: List[str] = []
            zscore_arr = np.zeros(n, dtype=int)

            sentiments: List[str] = []
            zscore = 0

            slope_win = min(chunk_size, 50)
            for i in range(n):
                start = max(0, i - chunk_size + 1)
                y_spread = spread_arr[start : i + 1]
                if len(y_spread) >= 2:
                    dev_val = float(y_spread.std(ddof=1)) * float(deviation_factor)
                else:
                    dev_val = 0.0

                s_start = max(0, i - slope_win + 1)
                y_vwap = vwap_arr[s_start : i + 1]
                w = len(y_vwap)
                if w >= 2:
                    x = np.arange(1, w + 1, dtype=float)
                    mean_x = (w + 1) * 0.5
                    denom = w * (w * w - 1.0) / 12.0
                    mean_y = float(y_vwap.mean())
                    slope = float(np.dot(x - mean_x, y_vwap - mean_y) / denom) if denom > 0 else 0.0
                else:
                    slope = 0.0
                    mean_y = float(y_vwap[0])

                dev_arr[i] = dev_val
                norm_slope = (slope / mean_y) * 10000.0 if (w >= 2 and mean_y > 0) else 0.0
                degree_arr[i] = math.degrees(math.atan(norm_slope))

                raw_slope = "negative" if (slope * 1000.0) < 0 else "positive"
                if (i + 1) % chunk_size == 0 or i == n - 1:
                    sentiments.append(raw_slope)
                    zscore = sum(1 if s == "positive" else -1 for s in sentiments)

                slope_arr.append(raw_slope)
                zscore_arr[i] = zscore

            out["middle"] = vwap_arr
            out["deviation"] = dev_arr
            out["upper"] = vwap_arr + dev_arr
            out["lower"] = vwap_arr - dev_arr
            out["uppertwo"] = vwap_arr + dev_arr * 2.0
            out["lowertwo"] = vwap_arr - dev_arr * 2.0
            out["upperthree"] = vwap_arr + dev_arr * 3.0
            out["lowerthree"] = vwap_arr - dev_arr * 3.0
            out["upperfour"] = vwap_arr + dev_arr * 4.0
            out["lowerfour"] = vwap_arr - dev_arr * 4.0
            out["degree"] = degree_arr
            out["slope"] = slope_arr
            out["zscore"] = zscore_arr
            out["deviationfactor"] = float(deviation_factor)
        else:
            sentiments_s: List[str] = []
            frames: List[pd.DataFrame] = []
            for start in range(0, n, chunk_size):
                end = min(start + chunk_size, n)
                du = cls._compute_chunk(out.iloc[start:end], deviation_factor=deviation_factor)
                xslope = du["slope"].iloc[-2] if len(du) >= 2 else du["slope"].iloc[-1]
                sentiments_s.append(xslope)
                zscore_s = sum(1 if s == "positive" else -1 for s in sentiments_s)
                if zscore_s > 2:
                    du["slope"] = "negative"
                elif zscore_s < -2:
                    du["slope"] = "positive"
                du["zscore"] = zscore_s
                frames.append(du)
            out = pd.concat(frames)

        # Entry: Green bar crossing +1σ (BUY) / Red bar crossing -1σ (SELL)
        prev_close = out["close"].shift(1)
        prev_lower = out["lower"].shift(1)
        prev_upper = out["upper"].shift(1)
        is_green = out["close"] > out["open"]
        is_red = out["close"] < out["open"]

        cross_above_u1 = (out["close"] > out["upper"]) & (prev_close <= prev_upper) & is_green
        cross_below_l1 = (out["close"] < out["lower"]) & (prev_close >= prev_lower) & is_red

        if use_slope:
            pos_trend = (out["slope"] == "positive") & (out["degree"] >= float(min_degree))
            neg_trend = (out["slope"] == "negative") & (out["degree"] <= -float(min_degree))
        else:
            pos_trend = pd.Series(True, index=out.index)
            neg_trend = pd.Series(True, index=out.index)

        out["buy_signal"] = np.where(pos_trend & cross_above_u1, out["close"], np.nan)
        out["sell_signal"] = np.where(neg_trend & cross_below_l1, out["close"], np.nan)
        return out

    @staticmethod
    def _step_trailing_exit(side: str, row: pd.Series, state: Dict[str, Any]) -> Tuple[Optional[str], str]:
        """Update trailing target state after ±2σ and check exit for one closed candle."""
        high_p = float(row["high"])
        low_p = float(row["low"])
        close_p = float(row["close"])
        mid = float(row["middle"])
        u1 = float(row["upper"])
        l1 = float(row["lower"])
        u2 = float(row["uppertwo"])
        l2 = float(row["lowertwo"])
        dev = float(row["deviation"])

        if side == "LONG":
            if high_p >= u2 or close_p >= u2 or state.get("trailing_active"):
                state["trailing_active"] = True
                state["peak_price"] = max(state.get("peak_price", high_p), high_p)
                candidate = max(u1, state["peak_price"] - dev)
                state["trail_stop"] = max(state.get("trail_stop", candidate), candidate)
            if state.get("trailing_active") and close_p <= state["trail_stop"]:
                return (
                    "BUYCLOSE",
                    f"StdDev Buy Trailing TP (+2σ): Close (${close_p:,.2f}) <= Trail (${state['trail_stop']:,.2f})",
                )
            if not state.get("trailing_active") and close_p <= l1:
                return (
                    "BUYCLOSE",
                    f"StdDev Buy Loss: Close (${close_p:,.2f}) <= -1σ (${l1:,.2f})",
                )
        elif side == "SHORT":
            if low_p <= l2 or close_p <= l2 or state.get("trailing_active"):
                state["trailing_active"] = True
                state["peak_price"] = min(state.get("peak_price", low_p), low_p)
                candidate = min(l1, state["peak_price"] + dev)
                state["trail_stop"] = min(state.get("trail_stop", candidate), candidate)
            if state.get("trailing_active") and close_p >= state["trail_stop"]:
                return (
                    "SELLCLOSE",
                    f"StdDev Sell Trailing TP (-2σ): Close (${close_p:,.2f}) >= Trail (${state['trail_stop']:,.2f})",
                )
            if not state.get("trailing_active") and close_p >= u1:
                return (
                    "SELLCLOSE",
                    f"StdDev Sell Loss: Close (${close_p:,.2f}) >= +1σ (${u1:,.2f})",
                )
        return None, ""

    @classmethod
    def evaluate_latest_signal(
        cls,
        df: pd.DataFrame,
        deviation_factor: float = 0.7,
        chunk_size: int = 500,
        rolling: bool = True,
        min_degree: float = 20.0,
        use_slope: bool = True,
        open_side: Optional[str] = None,
        open_notes: str = "",
        open_entry_time: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Evaluate the latest fully closed candle (row -2) for StdDev Regression."""
        if len(df) < 20:
            return {"signal": "NONE", "reason": "Insufficient data"}
        df_calc = cls.prepare_dataframe(
            df,
            deviation_factor=deviation_factor,
            chunk_size=chunk_size,
            rolling=rolling,
            min_degree=min_degree,
            use_slope=use_slope,
        )
        row = df_calc.iloc[-2]
        close_p = float(row["close"])
        u1 = float(row["upper"])

        signal = "NONE"
        reason = f"Holding ({open_side or 'FLAT'}): Close ${close_p:,.2f} | Mid ${float(row['middle']):,.2f} | Deg {float(row['degree']):.1f}°"
        if open_side in ("LONG", "SHORT"):
            closed_df = df_calc.iloc[:-1]
            if open_entry_time is not None:
                after_entry = closed_df[closed_df.index > open_entry_time]
                eval_df = after_entry if len(after_entry) > 0 else closed_df.iloc[-1:]
            else:
                eval_df = closed_df.iloc[-1:]
            trail_state: Dict[str, Any] = {}
            for _, eval_row in eval_df.iterrows():
                exit_sig, exit_reason = cls._step_trailing_exit(open_side, eval_row, trail_state)
                if exit_sig is not None:
                    signal = exit_sig
                    reason = exit_reason
                    break
        else:
            if not pd.isna(row["buy_signal"]):
                signal = "BUY"
                reason = f"StdDev BUY (+1σ Cross): deg={float(row['degree']):.1f}° & Close (${close_p:,.2f}) > +1σ (${u1:,.2f})"
            elif not pd.isna(row["sell_signal"]):
                signal = "SELL"
                reason = f"StdDev SELL (-1σ Cross): deg={float(row['degree']):.1f}° & Close (${close_p:,.2f}) < -1σ (${float(row['lower']):,.2f})"

        return {
            "signal": signal,
            "reason": reason,
            "timestamp": row.name,
            "price": close_p,
            "fast_ema": float(row["middle"]),
            "slow_ema": u1,
            "active_price": float(df_calc.iloc[-1]["close"]),
        }

    @classmethod
    def run_backtest(
        cls,
        df: pd.DataFrame,
        symbol: str = "BTCUSDT",
        deviation_factor: float = 0.7,
        chunk_size: int = 500,
        rolling: bool = True,
        min_degree: float = 20.0,
        use_slope: bool = True,
        qty: float = 1.0,
        fee_pct: float = 0.0005,
        chart_tail_n: int = 240,
    ) -> Dict[str, Any]:
        """Run a backtest of the StandardDeviation regression channel strategy."""
        if len(df) < 20:
            raise ValueError("Need at least 20 candles to run StandardDeviation backtest.")

        df_calc = cls.prepare_dataframe(
            df,
            deviation_factor=deviation_factor,
            chunk_size=chunk_size,
            rolling=rolling,
            min_degree=min_degree,
            use_slope=use_slope,
        )

        open_pos: Optional[Dict[str, Any]] = None
        trades: List[Dict[str, Any]] = []
        signals: List[Dict[str, Any]] = []
        cum_pnl = 0.0
        peak_pnl = 0.0
        max_dd = 0.0
        trade_seq = 0

        for i in range(1, len(df_calc)):
            row = df_calc.iloc[i]
            close_p = float(row["close"])
            ts = row.name

            if open_pos is None:
                if not pd.isna(row["buy_signal"]):
                    trade_seq += 1
                    deg_val = float(row["degree"])
                    reason = (
                        f"StdDev BUY (+1σ Cross): deg={deg_val:.1f}° & "
                        f"Close (${close_p:,.2f}) > +1σ (${float(row['upper']):,.2f}) | "
                        f"Trail TP after +2σ (${float(row['uppertwo']):,.2f}) / SL -1σ (${float(row['lower']):,.2f})"
                    )
                    open_pos = {
                        "id": trade_seq,
                        "symbol": symbol,
                        "side": "LONG",
                        "trail_state": {},
                        "entry_time": ts.isoformat(),
                        "entry_price": close_p,
                        "quantity": qty,
                        "cost": qty * close_p,
                        "entry_fee": qty * close_p * fee_pct,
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
                elif not pd.isna(row["sell_signal"]):
                    trade_seq += 1
                    deg_val = float(row["degree"])
                    reason = (
                        f"StdDev SELL (-1σ Cross): deg={deg_val:.1f}° & "
                        f"Close (${close_p:,.2f}) < -1σ (${float(row['lower']):,.2f}) | "
                        f"Trail TP after -2σ (${float(row['lowertwo']):,.2f}) / SL +1σ (${float(row['upper']):,.2f})"
                    )
                    open_pos = {
                        "id": trade_seq,
                        "symbol": symbol,
                        "side": "SHORT",
                        "trail_state": {},
                        "entry_time": ts.isoformat(),
                        "entry_price": close_p,
                        "quantity": qty,
                        "cost": qty * close_p,
                        "entry_fee": qty * close_p * fee_pct,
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
                exit_sig, exit_reason = cls._step_trailing_exit(open_pos["side"], row, open_pos["trail_state"])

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
                    # Close flat on exit so next entry respects min_degree and entry_kind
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
                "candles_tested": len(df_calc) - 1,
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
                "strategy": "stddev",
                "account_name": "Backtest (StdDev)",
                "market": "futures",
                "symbol": symbol,
                "interval": "",
                "fast_period": chunk_size,
                "slow_period": chunk_size,
                "vslow_period": chunk_size,
                "deviation_factor": deviation_factor,
                "timestamps": [ts.isoformat() for ts in chart_df.index],
                "unix_times": [int(ts.timestamp()) for ts in chart_df.index],
                "open": [float(v) for v in chart_df["open"]],
                "high": [float(v) for v in chart_df["high"]],
                "low": [float(v) for v in chart_df["low"]],
                "close": [float(v) for v in chart_df["close"]],
                "fast_ema": [float(v) for v in chart_df["middle"]],
                "slow_ema": [float(v) for v in chart_df["upper"]],
                "vslow_ema": [float(v) for v in chart_df["lower"]],
                "fast_std": {
                    "u05": [float(v) for v in chart_df["upper"]],
                    "l05": [float(v) for v in chart_df["lower"]],
                    "u10": [float(v) for v in chart_df["uppertwo"]],
                    "l10": [float(v) for v in chart_df["lowertwo"]],
                },
                "stddev_bands": {
                    "middle": [float(v) for v in chart_df["middle"]],
                    "upper": [float(v) for v in chart_df["upper"]],
                    "lower": [float(v) for v in chart_df["lower"]],
                    "uppertwo": [float(v) for v in chart_df["uppertwo"]],
                    "lowertwo": [float(v) for v in chart_df["lowertwo"]],
                    "upperthree": [float(v) for v in chart_df["upperthree"]],
                    "lowerthree": [float(v) for v in chart_df["lowerthree"]],
                    "vwap": [float(v) for v in chart_df["vwap"]],
                    "slope": str(chart_df["slope"].iloc[-1]) if len(chart_df) > 0 else "positive",
                    "degree": round(float(chart_df["degree"].iloc[-1]), 1) if len(chart_df) > 0 else 0.0,
                },
                "stddev_diff": [float(c - m) for c, m in zip(chart_df["close"], chart_df["middle"])],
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
