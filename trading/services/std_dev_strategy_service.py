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
        """Fit linear regression and ±1σ/±2σ/±3σ bands on a single chunk."""
        out = chunk_df.copy()
        n = len(out)
        nums = np.arange(n, dtype=float) + 1.0
        out["number"] = nums

        if n >= 2:
            slope, intercept = np.polyfit(nums, out["close"].to_numpy(dtype=float), 1)
            deviation = float(out["close"].std()) * float(deviation_factor)
        else:
            slope, intercept = 0.0, float(out["close"].iloc[0]) if n == 1 else 0.0
            deviation = 0.0

        middle = intercept + slope * nums
        out["middle"] = middle
        out["upper"] = middle + deviation
        out["lower"] = middle - deviation
        out["uppertwo"] = middle + deviation * 2.0
        out["lowertwo"] = middle - deviation * 2.0
        out["upperthree"] = middle + deviation * 3.0
        out["lowerthree"] = middle - deviation * 3.0
        out["deviation"] = deviation
        mean_y = float(out["close"].mean()) if n > 0 else 0.0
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

        if rolling:
            out = df.copy()
            closes = out["close"].to_numpy(dtype=float)

            middle_arr = np.zeros(n, dtype=float)
            dev_arr = np.zeros(n, dtype=float)
            degree_arr = np.zeros(n, dtype=float)
            slope_arr: List[str] = []
            zscore_arr = np.zeros(n, dtype=int)

            sentiments: List[str] = []
            zscore = 0

            for i in range(n):
                start = max(0, i - chunk_size + 1)
                y = closes[start : i + 1]
                w = len(y)
                if w >= 2:
                    x = np.arange(1, w + 1, dtype=float)
                    mean_x = (w + 1) * 0.5
                    denom = w * (w * w - 1.0) / 12.0
                    mean_y = float(y.mean())
                    slope = float(np.dot(x - mean_x, y - mean_y) / denom) if denom > 0 else 0.0
                    intercept = mean_y - slope * mean_x
                    mid_val = intercept + slope * w
                    dev_val = float(y.std(ddof=1)) * float(deviation_factor)
                else:
                    slope = 0.0
                    mid_val = float(y[0])
                    dev_val = 0.0

                middle_arr[i] = mid_val
                dev_arr[i] = dev_val
                norm_slope = (slope / mean_y) * 10000.0 if (w >= 2 and mean_y > 0) else 0.0
                degree_arr[i] = math.degrees(math.atan(norm_slope))

                raw_slope = "negative" if (slope * 1000.0) < 0 else "positive"
                if (i + 1) % chunk_size == 0 or i == n - 1:
                    sentiments.append(raw_slope)
                    zscore = sum(1 if s == "positive" else -1 for s in sentiments)

                eff_slope = raw_slope
                if zscore > 2:
                    eff_slope = "negative"
                elif zscore < -2:
                    eff_slope = "positive"
                slope_arr.append(eff_slope)
                zscore_arr[i] = zscore

            out["middle"] = middle_arr
            out["deviation"] = dev_arr
            out["upper"] = middle_arr + dev_arr
            out["lower"] = middle_arr - dev_arr
            out["uppertwo"] = middle_arr + dev_arr * 2.0
            out["lowertwo"] = middle_arr - dev_arr * 2.0
            out["upperthree"] = middle_arr + dev_arr * 3.0
            out["lowerthree"] = middle_arr - dev_arr * 3.0
            out["degree"] = degree_arr
            out["slope"] = slope_arr
            out["zscore"] = zscore_arr
            out["deviationfactor"] = float(deviation_factor)
        else:
            sentiments_s: List[str] = []
            frames: List[pd.DataFrame] = []
            for start in range(0, n, chunk_size):
                end = min(start + chunk_size, n)
                du = cls._compute_chunk(df.iloc[start:end], deviation_factor=deviation_factor)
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

        # Rolling VWAP
        typ_price = (out["high"] + out["low"] + out["close"] + out["open"]) / 4.0
        cum_vol = out["volume"].rolling(window=vwap_window, min_periods=1).sum()
        cum_pv = (typ_price * out["volume"]).rolling(window=vwap_window, min_periods=1).sum()
        out["vwap"] = np.where(cum_vol > 0, cum_pv / cum_vol, out["close"])

        # Actual crossover of the Middle regression line + VWAP filter, or bounce at -1σ / +1σ
        prev_close = out["close"].shift(1)
        prev_middle = out["middle"].shift(1)
        prev_low = out["low"].shift(1)
        prev_high = out["high"].shift(1)
        prev_lower = out["lower"].shift(1)
        prev_upper = out["upper"].shift(1)
        is_green = out["close"] > out["open"]
        is_red = out["close"] < out["open"]

        cross_above_mid = (out["close"] > out["middle"]) & (prev_close <= prev_middle) & (out["close"] > out["vwap"])
        cross_below_mid = (out["close"] < out["middle"]) & (prev_close >= prev_middle) & (out["close"] < out["vwap"])

        if use_slope:
            pos_trend = (out["slope"] == "positive") & (out["degree"] >= float(min_degree))
            neg_trend = (out["slope"] == "negative") & (out["degree"] <= -float(min_degree))
        else:
            pos_trend = pd.Series(True, index=out.index)
            neg_trend = pd.Series(True, index=out.index)

        bounce_at_l1 = pos_trend & ((out["low"] <= out["lower"]) | (prev_low <= prev_lower)) & is_green & (out["close"] > out["lower"]) & (out["close"] > out["vwap"])
        reject_at_u1 = neg_trend & ((out["high"] >= out["upper"]) | (prev_high >= prev_upper)) & is_red & (out["close"] < out["upper"]) & (out["close"] < out["vwap"])

        out["buy_mid"] = pos_trend & cross_above_mid
        out["buy_l1"] = bounce_at_l1
        out["sell_mid"] = neg_trend & cross_below_mid
        out["sell_u1"] = reject_at_u1

        out["buy_signal"] = np.where(out["buy_mid"] | out["buy_l1"], out["close"], np.nan)
        out["sell_signal"] = np.where(out["sell_mid"] | out["sell_u1"], out["close"], np.nan)
        return out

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
        prev = df_calc.iloc[-3]
        open_p, high_p, low_p, close_p = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        p_open, p_high, p_low, p_close = float(prev["open"]), float(prev["high"]), float(prev["low"]), float(prev["close"])
        is_green, is_red = close_p > open_p, close_p < open_p
        prev_green, prev_red = p_close > p_open, p_close < p_open
        u1, l1 = float(row["upper"]), float(row["lower"])
        u2, l2 = float(row["uppertwo"]), float(row["lowertwo"])
        p_u1, p_l1 = float(prev["upper"]), float(prev["lower"])
        cur_body, prev_body = abs(close_p - open_p), abs(p_close - p_open)

        signal = "NONE"
        reason = f"Holding ({open_side or 'FLAT'}): Close ${close_p:,.2f} | Mid ${float(row['middle']):,.2f} | Deg {float(row['degree']):.1f}°"
        if open_side == "LONG":
            is_l1 = "(-1σ Bounce)" in (open_notes or "")
            if is_l1:
                if close_p >= u1:
                    signal = "BUYCLOSE"
                    reason = f"StdDev Buy Profit (-1σ->+1σ): Close (${close_p:,.2f}) >= +1σ (${u1:,.2f})"
                elif close_p <= l2:
                    signal = "BUYCLOSE"
                    reason = f"StdDev Buy Loss (-1σ SL): Close (${close_p:,.2f}) <= -2σ (${l2:,.2f})"
            else:
                if prev_green and is_red and cur_body > prev_body and (high_p >= u1 or p_high >= p_u1):
                    signal = "BUYCLOSE"
                    reason = f"StdDev Buy Profit: Bigger Red reversal after +1σ (${u1:,.2f}) @ ${close_p:,.2f}"
                elif close_p <= l1:
                    signal = "BUYCLOSE"
                    reason = f"StdDev Buy Loss: Close (${close_p:,.2f}) <= -1σ (${l1:,.2f})"
        elif open_side == "SHORT":
            is_u1 = "(+1σ Reject)" in (open_notes or "")
            if is_u1:
                if close_p <= l1:
                    signal = "SELLCLOSE"
                    reason = f"StdDev Sell Profit (+1σ->-1σ): Close (${close_p:,.2f}) <= -1σ (${l1:,.2f})"
                elif close_p >= u2:
                    signal = "SELLCLOSE"
                    reason = f"StdDev Sell Loss (+1σ SL): Close (${close_p:,.2f}) >= +2σ (${u2:,.2f})"
            else:
                if prev_red and is_green and cur_body > prev_body and (low_p <= l1 or p_low <= p_l1):
                    signal = "SELLCLOSE"
                    reason = f"StdDev Sell Profit: Bigger Green reversal after -1σ (${l1:,.2f}) @ ${close_p:,.2f}"
                elif close_p >= u1:
                    signal = "SELLCLOSE"
                    reason = f"StdDev Sell Loss: Close (${close_p:,.2f}) >= +1σ (${u1:,.2f})"
        else:
            if not pd.isna(row["buy_signal"]):
                signal = "BUY"
                tag = "(-1σ Bounce)" if (bool(row["buy_l1"]) and not bool(row["buy_mid"])) else "(Mid+VWAP)"
                reason = f"StdDev BUY {tag}: deg={float(row['degree']):.1f}° @ ${close_p:,.2f}"
            elif not pd.isna(row["sell_signal"]):
                signal = "SELL"
                tag = "(+1σ Reject)" if (bool(row["sell_u1"]) and not bool(row["sell_mid"])) else "(Mid+VWAP)"
                reason = f"StdDev SELL {tag}: deg={float(row['degree']):.1f}° @ ${close_p:,.2f}"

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
            prev = df_calc.iloc[i - 1]
            open_p = float(row["open"])
            high_p = float(row["high"])
            low_p = float(row["low"])
            close_p = float(row["close"])
            p_open = float(prev["open"])
            p_high = float(prev["high"])
            p_low = float(prev["low"])
            p_close = float(prev["close"])
            is_green = close_p > open_p
            is_red = close_p < open_p
            prev_green = p_close > p_open
            prev_red = p_close < p_open
            dev = float(row["deviation"])
            ts = row.name

            if open_pos is None:
                if not pd.isna(row["buy_signal"]):
                    trade_seq += 1
                    is_l1 = bool(row["buy_l1"]) and not bool(row["buy_mid"])
                    entry_kind = "L1" if is_l1 else "MID"
                    deg_val = float(row["degree"])
                    if is_l1:
                        reason = (
                            f"StdDev BUY (-1σ Bounce): deg={deg_val:.1f}° & "
                            f"Close (${close_p:,.2f}) > -1σ (${float(row['lower']):,.2f}) | "
                            f"TP +1σ (${float(row['upper']):,.2f}) / SL -2σ (${float(row['lowertwo']):,.2f})"
                        )
                    else:
                        reason = (
                            f"StdDev BUY (Mid+VWAP): deg={deg_val:.1f}° & "
                            f"Close (${close_p:,.2f}) > Middle (${float(row['middle']):,.2f}) | "
                            f"TP Red>Green after +1σ / SL -1σ (${float(row['lower']):,.2f})"
                        )
                    open_pos = {
                        "id": trade_seq,
                        "symbol": symbol,
                        "side": "LONG",
                        "entry_kind": entry_kind,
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
                    is_u1 = bool(row["sell_u1"]) and not bool(row["sell_mid"])
                    entry_kind = "U1" if is_u1 else "MID"
                    deg_val = float(row["degree"])
                    if is_u1:
                        reason = (
                            f"StdDev SELL (+1σ Reject): deg={deg_val:.1f}° & "
                            f"Close (${close_p:,.2f}) < +1σ (${float(row['upper']):,.2f}) | "
                            f"TP -1σ (${float(row['lower']):,.2f}) / SL +2σ (${float(row['uppertwo']):,.2f})"
                        )
                    else:
                        reason = (
                            f"StdDev SELL (Mid+VWAP): deg={deg_val:.1f}° & "
                            f"Close (${close_p:,.2f}) < Middle (${float(row['middle']):,.2f}) | "
                            f"TP Green>Red after -1σ / SL +1σ (${float(row['upper']):,.2f})"
                        )
                    open_pos = {
                        "id": trade_seq,
                        "symbol": symbol,
                        "side": "SHORT",
                        "entry_kind": entry_kind,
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
                exit_sig = None
                exit_reason = ""
                u1 = float(row["upper"])
                l1 = float(row["lower"])
                u2 = float(row["uppertwo"])
                l2 = float(row["lowertwo"])
                p_u1 = float(prev["upper"])
                p_l1 = float(prev["lower"])
                cur_body = abs(close_p - open_p)
                prev_body = abs(p_close - p_open)
                if open_pos["side"] == "LONG":
                    if open_pos.get("entry_kind") == "L1":
                        if close_p >= u1:
                            exit_sig = "BUYCLOSE"
                            exit_reason = f"StdDev Buy Profit (-1σ->+1σ): Close (${close_p:,.2f}) >= +1σ (${u1:,.2f})"
                        elif close_p <= l2:
                            exit_sig = "BUYCLOSE"
                            exit_reason = f"StdDev Buy Loss (-1σ SL): Close (${close_p:,.2f}) <= -2σ (${l2:,.2f})"
                    else:
                        if prev_green and is_red and cur_body > prev_body and (high_p >= u1 or p_high >= p_u1):
                            exit_sig = "BUYCLOSE"
                            exit_reason = f"StdDev Buy Profit: Bigger Red reversal ({cur_body:.2f} > {prev_body:.2f}) after +1σ (${u1:,.2f}) @ ${close_p:,.2f}"
                        elif close_p <= l1:
                            exit_sig = "BUYCLOSE"
                            exit_reason = f"StdDev Buy Loss: Close (${close_p:,.2f}) <= -1σ (${l1:,.2f})"
                else:
                    if open_pos.get("entry_kind") == "U1":
                        if close_p <= l1:
                            exit_sig = "SELLCLOSE"
                            exit_reason = f"StdDev Sell Profit (+1σ->-1σ): Close (${close_p:,.2f}) <= -1σ (${l1:,.2f})"
                        elif close_p >= u2:
                            exit_sig = "SELLCLOSE"
                            exit_reason = f"StdDev Sell Loss (+1σ SL): Close (${close_p:,.2f}) >= +2σ (${u2:,.2f})"
                    else:
                        if prev_red and is_green and cur_body > prev_body and (low_p <= l1 or p_low <= p_l1):
                            exit_sig = "SELLCLOSE"
                            exit_reason = f"StdDev Sell Profit: Bigger Green reversal ({cur_body:.2f} > {prev_body:.2f}) after -1σ (${l1:,.2f}) @ ${close_p:,.2f}"
                        elif close_p >= u1:
                            exit_sig = "SELLCLOSE"
                            exit_reason = f"StdDev Sell Loss: Close (${close_p:,.2f}) >= +1σ (${u1:,.2f})"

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
                        "notes": f"{open_pos['notes']} | {exit_reason}",
                    })
                    signals.append({
                        "account_name": "Backtest",
                        "timestamp": ts.isoformat(),
                        "symbol": symbol,
                        "signal": exit_sig,
                        "price": close_p,
                        "executed": True,
                        "message": exit_reason,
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
