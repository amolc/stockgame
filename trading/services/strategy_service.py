import numpy as np
import pandas as pd
from typing import Dict, Any, Optional

from trading.services.heikin_ashi import to_heikin_ashi


class StrategyService:
    @staticmethod
    def calculate_emas(
        df: pd.DataFrame,
        fast_period: int = 20,
        slow_period: int = 50,
        vslow_period: int = 50,
    ) -> pd.DataFrame:
        df = df.copy()
        close = df["close"].astype(float)
        fast_ema = close.ewm(span=fast_period, adjust=False).mean()
        slow_ema = close.ewm(span=slow_period, adjust=False).mean()
        vslow_ema = close.ewm(span=vslow_period, adjust=False).mean()
        df[f"EMA_{fast_period}"] = fast_ema
        df[f"EMA_{slow_period}"] = slow_ema
        df["EMA_VSLOW"] = vslow_ema
        std = close.rolling(window=vslow_period, min_periods=1).std(ddof=0).fillna(0.0)
        df["EMA_STD_05_UP"] = vslow_ema + 0.5 * std
        df["EMA_STD_05_DN"] = vslow_ema - 0.5 * std
        df["EMA_STD_10_UP"] = vslow_ema + 1.0 * std
        df["EMA_STD_10_DN"] = vslow_ema - 1.0 * std
        return df

    @staticmethod
    def _second_last_candle_close(df_calc: pd.DataFrame, idx: int, is_green: bool) -> Optional[float]:
        """Return the close price of the 2nd most recent green (or red) candle before `idx`."""
        found = 0
        for j in range(idx - 1, -1, -1):
            row = df_calc.iloc[j]
            c = float(row["close"])
            o = float(row["open"])
            if (c > o) if is_green else (c < o):
                found += 1
                if found == 2:
                    return c
        return None

    @classmethod
    def _evaluate_candle_at(
        cls,
        df_calc: pd.DataFrame,
        idx: int,
        fast_period: int,
        slow_period: int,
        vslow_period: int,
        open_side: Optional[str],
    ) -> Dict[str, Any]:
        """Evaluate BUY, BUYCLOSE, SELL, or SELLCLOSE at closed candle index `idx`."""
        fast_col = f"EMA_{fast_period}"
        slow_col = f"EMA_{slow_period}"

        latest = df_calc.iloc[idx]
        prev = df_calc.iloc[idx - 1]

        fast_now = float(latest[fast_col])
        slow_now = float(latest[slow_col])
        vslow_now = float(latest["EMA_VSLOW"])

        l_open, l_high, l_low, l_close = float(latest["open"]), float(latest["high"]), float(latest["low"]), float(latest["close"])
        p_open, p_high, p_low, p_close = float(prev["open"]), float(prev["high"]), float(prev["low"]), float(prev["close"])
        p_slow = float(prev[slow_col])

        is_green = l_close > l_open
        is_red = l_close < l_open
        prev_green = p_close > p_open
        prev_red = p_close < p_open

        signal = "NONE"
        reason = f"Holding ({open_side or 'FLAT'}): Close ${l_close:,.2f} | Slow{slow_period} ${slow_now:,.2f} | VSlow{vslow_period} ${vslow_now:,.2f}"
        if open_side == "LONG":
            if is_red:
                sl_level = cls._second_last_candle_close(df_calc, idx, is_green=True)
                if sl_level is not None and l_close < sl_level:
                    signal = "BUYCLOSE"
                    reason = f"Condition: LONG Trailing SL — Red close (${l_close:,.2f}) < 2nd-last Green close (${sl_level:,.2f})"
        elif open_side == "SHORT":
            if is_green:
                sl_level = cls._second_last_candle_close(df_calc, idx, is_green=False)
                if sl_level is not None and l_close > sl_level:
                    signal = "SELLCLOSE"
                    reason = f"Condition: SHORT Trailing SL — Green close (${l_close:,.2f}) > 2nd-last Red close (${sl_level:,.2f})"
        else:
            if l_close > vslow_now and prev_red and is_green and (p_low <= p_slow or l_low <= slow_now) and l_close > slow_now:
                signal = "BUY"
                reason = (
                    f"Condition: Uptrend (Close ${l_close:,.2f} > VSlow{vslow_period} ${vslow_now:,.2f}) "
                    f"+ Red->Green reversal touching Slow{slow_period} (${slow_now:,.2f})"
                )
            elif l_close < vslow_now and prev_green and is_red and (p_high >= p_slow or l_high >= slow_now) and l_close < slow_now:
                signal = "SELL"
                reason = (
                    f"Condition: Downtrend (Close ${l_close:,.2f} < VSlow{vslow_period} ${vslow_now:,.2f}) "
                    f"+ Green->Red reversal touching Slow{slow_period} (${slow_now:,.2f})"
                )

        return {
            "signal": signal,
            "reason": reason,
            "timestamp": latest.name,
            "price": l_close,
            "fast_ema": fast_now,
            "slow_ema": slow_now,
            "vslow_ema": vslow_now,
            "fast_prev": float(prev[fast_col]),
            "slow_prev": p_slow,
        }

    @classmethod
    def evaluate_latest_signal(
        cls,
        df: pd.DataFrame,
        fast_period: int = 20,
        slow_period: int = 50,
        vslow_period: int = 50,
        open_side: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Evaluates the latest fully closed candle (row -2) against row -3:
        - BUY: Trend above VSlow EMA (50), Red->Green reversal candle touching Slow EMA (21).
        - BUYCLOSE: When LONG, trailing SL when latest candle is Red and closes below 2nd-last Green candle close.
        - SELL: Trend below VSlow EMA (50), Green->Red reversal candle touching Slow EMA (21).
        - SELLCLOSE: When SHORT, trailing SL when latest candle is Green and closes above 2nd-last Red candle close.
        """
        df_calc = cls.calculate_emas(
            to_heikin_ashi(df),
            fast_period=fast_period,
            slow_period=slow_period,
            vslow_period=vslow_period,
        )

        if len(df_calc) < max(fast_period, slow_period, vslow_period) + 2:
            return {"signal": "NONE", "reason": "Insufficient data"}

        res = cls._evaluate_candle_at(
            df_calc,
            idx=len(df_calc) - 2,
            fast_period=fast_period,
            slow_period=slow_period,
            vslow_period=vslow_period,
            open_side=open_side,
        )
        res["active_price"] = float(df_calc.iloc[-1]["close"])
        return res

    @staticmethod
    def calculate_rsi_sr(
        df: pd.DataFrame,
        length: int = 14,
        ob_thresh: int = 70,
        bull_zone: int = 60,
        bear_zone: int = 40,
        os_thresh: int = 30,
        tail_n: int = 120,
    ) -> Dict[str, Any]:
        """
        Compute RSI Support & Resistance Zones + Reverse RSI price targets
        (ported from Pine Script 'RSI Support & Resistance by DGT').
        """
        if df.empty or len(df) < length + 2:
            return {
                "rsi": [],
                "ob_cross": [],
                "bull_zone": [],
                "bear_zone": [],
                "os_cross": [],
                "reverse_rsi": {},
                "current_rsi": None,
            }

        close = df["close"].astype(float)
        high = df["high"].astype(float)
        low = df["low"].astype(float)

        change = close.diff()
        gain = change.clip(lower=0.0).fillna(0.0)
        loss = (-change.clip(upper=0.0)).fillna(0.0)

        # Wilder's RMA (alpha = 1 / length)
        avg_gain = gain.ewm(alpha=1.0 / length, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1.0 / length, adjust=False).mean()

        rs = avg_gain / avg_loss.replace(0.0, np.nan)
        rsi = 100.0 - (100.0 / (1.0 + rs))
        rsi = rsi.where(avg_loss != 0.0, 100.0).fillna(50.0)

        avg_high = (high + close) / 2.0
        avg_low = (low + close) / 2.0

        def _get_sr_series(thresh: int, cross_mode: str) -> list[Optional[float]]:
            vals: list[Optional[float]] = []
            cur = 0.0
            osc = rsi.to_numpy()
            ah = avg_high.to_numpy()
            al = avg_low.to_numpy()
            for i in range(len(osc)):
                if i > 0:
                    if cross_mode in ("over", "both") and osc[i] > thresh and osc[i - 1] <= thresh:
                        cur = float(ah[i])
                    if cross_mode in ("under", "both") and osc[i] < thresh and osc[i - 1] >= thresh:
                        cur = float(al[i])
                vals.append(round(cur, 6) if cur > 0.0 else None)
            return vals[-tail_n:]

        def _reverse_rsi(target: int, src: float, ag: float, al_val: float, cur_rsi: float) -> float:
            rs_t = target / max(100.0 - target, 0.001)
            if target > cur_rsi:
                gain_new = rs_t * al_val * length - ag * (length - 1)
                return float(src + gain_new) if gain_new > 0 else float(src)
            if target < cur_rsi:
                loss_new = ag / max(rs_t, 0.0001) * length - al_val * (length - 1)
                return float(src - loss_new) if loss_new > 0 else float(src)
            return float(src)

        cur_src = float(close.iloc[-1])
        cur_ag = float(avg_gain.iloc[-1])
        cur_al = float(avg_loss.iloc[-1])
        cur_rsi = float(rsi.iloc[-1])

        reverse_rsi = {
            str(t): round(_reverse_rsi(t, cur_src, cur_ag, cur_al, cur_rsi), 4)
            for t in (ob_thresh, bull_zone, 50, bear_zone, os_thresh)
        }

        def _get_sr_segments(thresh: int, cross_mode: str, kind: str) -> list[Dict[str, Any]]:
            osc = rsi.to_numpy()
            ah = avg_high.to_numpy()
            al = avg_low.to_numpy()
            n = len(osc)
            tail_start = max(0, n - tail_n)
            segs: list[Dict[str, Any]] = []
            for i in range(max(1, tail_start), n):
                price_val = None
                if cross_mode in ("over", "both") and osc[i] > thresh and osc[i - 1] <= thresh:
                    price_val = float(ah[i])
                elif cross_mode in ("under", "both") and osc[i] < thresh and osc[i - 1] >= thresh:
                    price_val = float(al[i])
                if price_val is not None and price_val > 0.0:
                    s_idx = i - tail_start
                    e_idx = min(s_idx + 50, (n - tail_start) - 1)
                    if e_idx > s_idx:
                        segs.append({
                            "kind": kind,
                            "price": round(price_val, 6),
                            "start_idx": s_idx,
                            "end_idx": e_idx,
                        })
            return segs

        sr_segments = (
            _get_sr_segments(ob_thresh, "over", "ob")
            + _get_sr_segments(bull_zone, "both", "bull")
            + _get_sr_segments(bear_zone, "both", "bear")
            + _get_sr_segments(os_thresh, "under", "os")
        )

        return {
            "rsi": [round(float(v), 2) for v in rsi.iloc[-tail_n:]],
            "ob_cross": _get_sr_series(ob_thresh, "over"),
            "bull_zone": _get_sr_series(bull_zone, "both"),
            "bear_zone": _get_sr_series(bear_zone, "both"),
            "os_cross": _get_sr_series(os_thresh, "under"),
            "sr_segments": sr_segments,
            "reverse_rsi": reverse_rsi,
            "current_rsi": round(cur_rsi, 2),
        }

    @classmethod
    def run_backtest(
        cls,
        df: pd.DataFrame,
        symbol: str,
        fast_period: int = 9,
        slow_period: int = 21,
        vslow_period: int = 50,
        qty: float = 1.0,
        fee_pct: float = 0.001,
        chart_tail_n: int = 120,
    ) -> Dict[str, Any]:
        """Run a bar-by-bar backtest of the VSlow Trend + Slow EMA Pullback + Std-Dev Exit strategy."""
        df = to_heikin_ashi(df)
        df_calc = cls.calculate_emas(
            df,
            fast_period=fast_period,
            slow_period=slow_period,
            vslow_period=vslow_period,
        )
        start_idx = max(fast_period, slow_period, vslow_period) + 2
        if len(df_calc) <= start_idx:
            raise ValueError(f"Not enough candles ({len(df_calc)}) for EMA {fast_period}/{slow_period}/{vslow_period}.")

        slow_col = f"EMA_{slow_period}"
        fast_col = f"EMA_{fast_period}"

        open_pos: Optional[Dict[str, Any]] = None
        trades: list[Dict[str, Any]] = []
        signals: list[Dict[str, Any]] = []
        cum_pnl = 0.0
        peak_pnl = 0.0
        max_dd = 0.0
        trade_seq = 0

        for i in range(start_idx, len(df_calc)):
            latest = df_calc.iloc[i]
            l_close = float(latest["close"])
            ev = cls._evaluate_candle_at(
                df_calc,
                idx=i,
                fast_period=fast_period,
                slow_period=slow_period,
                vslow_period=vslow_period,
                open_side=open_pos["side"] if open_pos is not None else None,
            )
            sig = ev["signal"]
            reason = ev["reason"]
            fast_now = ev["fast_ema"]
            slow_now = ev["slow_ema"]

            if sig in ("BUY", "SELL"):
                trade_seq += 1
                side = "LONG" if sig == "BUY" else "SHORT"
                entry_cost = qty * l_close
                open_pos = {
                    "id": trade_seq,
                    "symbol": symbol,
                    "side": side,
                    "entry_time": latest.name.isoformat(),
                    "entry_price": l_close,
                    "quantity": qty,
                    "cost": entry_cost,
                    "entry_fee": entry_cost * fee_pct,
                    "notes": reason,
                }
                signals.append({
                    "account_name": "Backtest",
                    "timestamp": latest.name.isoformat(),
                    "symbol": symbol,
                    "signal": sig,
                    "price": l_close,
                    "fast_ema": fast_now,
                    "slow_ema": slow_now,
                    "executed": True,
                    "message": reason,
                })
            elif sig in ("BUYCLOSE", "SELLCLOSE") and open_pos is not None:
                exit_val = qty * l_close
                exit_fee = exit_val * fee_pct
                gross = (l_close - open_pos["entry_price"]) * qty if open_pos["side"] == "LONG" else (open_pos["entry_price"] - l_close) * qty
                net_pnl = gross - open_pos["entry_fee"] - exit_fee
                pnl_pct = (net_pnl / open_pos["cost"] * 100.0) if open_pos["cost"] else 0.0
                cum_pnl += net_pnl
                peak_pnl = max(peak_pnl, cum_pnl)
                max_dd = max(max_dd, peak_pnl - cum_pnl)
                outcome_tag = "WIN" if net_pnl > 0 else "STOPLOSS"
                tagged_exit = f"[{outcome_tag} | ${net_pnl:+,.2f}] {reason}"
                trades.append({
                    "id": open_pos["id"],
                    "account_name": "Backtest",
                    "symbol": symbol,
                    "status": "CLOSED",
                    "side": open_pos["side"],
                    "entry_time": open_pos["entry_time"],
                    "entry_price": open_pos["entry_price"],
                    "quantity": qty,
                    "cost": open_pos["cost"],
                    "exit_time": latest.name.isoformat(),
                    "exit_price": l_close,
                    "pnl": round(net_pnl, 4),
                    "pnl_pct": round(pnl_pct, 2),
                    "is_win": net_pnl > 0,
                    "notes": f"{open_pos['notes']} | {tagged_exit}",
                })
                open_pos = None
                signals.append({
                    "account_name": "Backtest",
                    "timestamp": latest.name.isoformat(),
                    "symbol": symbol,
                    "signal": sig,
                    "price": l_close,
                    "fast_ema": fast_now,
                    "slow_ema": slow_now,
                    "executed": True,
                    "message": tagged_exit,
                })

        if open_pos is not None:
            trades.append({
                "id": open_pos["id"],
                "account_name": "Backtest",
                "symbol": symbol,
                "status": "OPEN",
                "side": open_pos["side"],
                "entry_time": open_pos["entry_time"],
                "entry_price": open_pos["entry_price"],
                "quantity": qty,
                "cost": open_pos["cost"],
                "exit_time": None,
                "exit_price": None,
                "pnl": None,
                "pnl_pct": None,
                "is_win": False,
                "notes": open_pos["notes"],
            })

        closed_trades = [t for t in trades if t["status"] == "CLOSED"]
        wins = sum(1 for t in closed_trades if t["is_win"])
        losses = len(closed_trades) - wins
        win_rate = round((wins / len(closed_trades) * 100.0), 1) if closed_trades else 0.0

        chart_df = df_calc.tail(chart_tail_n)
        rsi_sr = cls.calculate_rsi_sr(df, tail_n=len(chart_df))

        return {
            "summary": {
                "candles_tested": len(df_calc) - start_idx,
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
                "account_name": "Backtest",
                "market": "futures",
                "symbol": symbol,
                "interval": "",
                "fast_period": fast_period,
                "slow_period": slow_period,
                "vslow_period": vslow_period,
                "timestamps": [ts.isoformat() for ts in chart_df.index],
                "unix_times": [int(ts.timestamp()) for ts in chart_df.index],
                "open": [float(v) for v in chart_df["open"]],
                "high": [float(v) for v in chart_df["high"]],
                "low": [float(v) for v in chart_df["low"]],
                "close": [float(v) for v in chart_df["close"]],
                "fast_ema": [float(v) for v in chart_df[fast_col]],
                "slow_ema": [float(v) for v in chart_df[slow_col]],
                "vslow_ema": [float(v) for v in chart_df["EMA_VSLOW"]],
                "fast_std": {
                    "u05": [float(v) for v in chart_df["EMA_STD_05_UP"]],
                    "l05": [float(v) for v in chart_df["EMA_STD_05_DN"]],
                    "u10": [float(v) for v in chart_df["EMA_STD_10_UP"]],
                    "l10": [float(v) for v in chart_df["EMA_STD_10_DN"]],
                },
                "rsi_sr": rsi_sr,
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
