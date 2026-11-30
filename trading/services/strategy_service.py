import numpy as np
import pandas as pd
from typing import Dict, Any, Optional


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
        - BUYCLOSE: When LONG, first Red candle touching VSlow +0.5/+1.0 std-dev (or breaking below VSlow).
        - SELL: Trend below VSlow EMA (50), Green->Red reversal candle touching Slow EMA (21).
        - SELLCLOSE: When SHORT, first Green candle touching VSlow -0.5/-1.0 std-dev (or breaking above VSlow).
        """
        df_calc = cls.calculate_emas(
            df,
            fast_period=fast_period,
            slow_period=slow_period,
            vslow_period=vslow_period,
        )

        if len(df_calc) < max(fast_period, slow_period, vslow_period) + 2:
            return {"signal": "NONE", "reason": "Insufficient data"}

        fast_col = f"EMA_{fast_period}"
        slow_col = f"EMA_{slow_period}"

        # row -2 is the latest fully closed candle
        latest = df_calc.iloc[-2]
        prev = df_calc.iloc[-3]

        fast_now = float(latest[fast_col])
        slow_now = float(latest[slow_col])
        vslow_now = float(latest["EMA_VSLOW"])
        std05_up = float(latest["EMA_STD_05_UP"])
        std05_dn = float(latest["EMA_STD_05_DN"])
        std10_up = float(latest["EMA_STD_10_UP"])
        std10_dn = float(latest["EMA_STD_10_DN"])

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
            if is_red and l_high >= std05_up:
                signal = "BUYCLOSE"
                band_lbl = f"+1.0σ (${std10_up:,.2f})" if l_high >= std10_up else f"+0.5σ (${std05_up:,.2f})"
                reason = f"Condition: LONG TP — Red candle high (${l_high:,.2f}) touched VSlow {band_lbl}"
            elif is_red and l_close < vslow_now:
                signal = "BUYCLOSE"
                reason = f"Condition: LONG Exit — Red candle closed (${l_close:,.2f}) below VSlow{vslow_period} (${vslow_now:,.2f})"
        elif open_side == "SHORT":
            if is_green and l_low <= std05_dn:
                signal = "SELLCLOSE"
                band_lbl = f"-1.0σ (${std10_dn:,.2f})" if l_low <= std10_dn else f"-0.5σ (${std05_dn:,.2f})"
                reason = f"Condition: SHORT TP — Green candle low (${l_low:,.2f}) touched VSlow {band_lbl}"
            elif is_green and l_close > vslow_now:
                signal = "SELLCLOSE"
                reason = f"Condition: SHORT Exit — Green candle closed (${l_close:,.2f}) above VSlow{vslow_period} (${vslow_now:,.2f})"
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
            "active_price": float(df_calc.iloc[-1]["close"]),
        }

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
