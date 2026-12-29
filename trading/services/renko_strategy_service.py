"""Ai Renko + HTF VWAP trend-following strategy service."""

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from trading.services.heikin_ashi import to_heikin_ashi


class RenkoStrategyService:
    """Trend-following strategy using resampled Renko bricks and HTF VWAP filter."""

    DEFAULT_PARAMS: Dict[str, Any] = {
        "renko_timeframe": "3min",
        "brick_multiplier": 2.0,
        "entry_bricks": 2,
        "exit_bricks": 2,
        "htf_vwap_timeframe": "15min",
        "htf_vwap_window": 18,
        "entry_vwap_window": 18,
        "tp_atr_mult": 0.0,
        "sl_atr_mult": 0.0,
        "breakeven_wait_min": 0,
        "breakeven_min_bricks": 0.25,
        "stop_loss_bricks": 2.0,
        "profit_arm_bricks": 2.0,
        "profit_giveback_bricks": 1.0,
        "max_entry_dist_bricks": 0.0,
    }

    @staticmethod
    def _rolling_vwap(df: pd.DataFrame, window: int) -> np.ndarray:
        typ = (df["high"] + df["low"] + df["close"] + df["open"]) / 4.0
        cum_vol = df["volume"].rolling(window=max(1, int(window)), min_periods=1).sum()
        cum_pv = (typ * df["volume"]).rolling(window=max(1, int(window)), min_periods=1).sum()
        return np.where(cum_vol > 0, cum_pv / cum_vol, df["close"])

    @staticmethod
    def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
        """Compute rolling ATR(period) on OHLC data."""
        prev_c = df["close"].shift(1).fillna(df["close"])
        tr = pd.concat([
            (df["high"] - df["low"]).abs(),
            (df["high"] - prev_c).abs(),
            (df["low"] - prev_c).abs(),
        ], axis=1).max(axis=1)
        return tr.rolling(window=max(1, int(period)), min_periods=1).mean()

    @classmethod
    def prepare_dataframe(
        cls,
        df: pd.DataFrame,
        renko_timeframe: str = "15min",
        brick_multiplier: float = 2.0,
        entry_bricks: int = 2,
        exit_bricks: int = 1,
        htf_vwap_timeframe: str = "15min",
        htf_vwap_window: int = 18,
        entry_vwap_window: int = 18,
        df_1m: Optional[pd.DataFrame] = None,
        max_entry_dist_bricks: float = 0.0,
    ) -> pd.DataFrame:
        """Compute 5m VWAP, HTF VWAP, causal Renko bricks, and entry/exit signals."""
        n = len(df)
        if n == 0:
            return df.copy()

        out = df.copy()
        entry_win = max(1, int(entry_vwap_window or 18))
        htf_win = max(1, int(htf_vwap_window or 18))
        mult = max(0.2, float(brick_multiplier or 2.0))
        ent_b = max(1, int(entry_bricks or 2))
        ext_b = max(1, int(exit_bricks or 1))
        renko_tf = str(renko_timeframe or "3min")
        htf_tf = str(htf_vwap_timeframe or "15min")

        out["vwap"] = cls._rolling_vwap(out, entry_win)
        out["middle"] = out["vwap"]
        out["exit_vwap"] = out["vwap"]

        # ATR(14) on the strategy (Renko) timeframe, not on 1-minute candles.
        # A 1m ATR is ~3-15x smaller than the brick scale, so ATR-based SL/TP
        # triggered sub-brick, near-instant exits (e.g. SOXL stopped out for
        # -$0.08 on a 0.1% move). Keeping ATR on the brick timeframe makes the
        # SL/TP distances comparable to the hard brick stop.
        if isinstance(out.index, pd.DatetimeIndex):
            try:
                df_atr = out.resample(renko_tf).agg({
                    "open": "first",
                    "high": "max",
                    "low": "min",
                    "close": "last",
                }).dropna(subset=["close"])
                if not df_atr.empty:
                    atr_tf = cls.compute_atr(df_atr, period=14)
                    atr_s = pd.Series(atr_tf, index=df_atr.index)
                    out["atr"] = atr_s.reindex(out.index, method="ffill").bfill().to_numpy(dtype=float)
                else:
                    out["atr"] = cls.compute_atr(out, period=14).to_numpy(dtype=float)
            except Exception:
                out["atr"] = cls.compute_atr(out, period=14).to_numpy(dtype=float)
        else:
            out["atr"] = cls.compute_atr(out, period=14).to_numpy(dtype=float)

        if isinstance(out.index, pd.DatetimeIndex) and n > 0:
            try:
                df_htf = out.resample(htf_tf).agg({
                    "open": "first",
                    "high": "max",
                    "low": "min",
                    "close": "last",
                    "volume": "sum",
                }).dropna(subset=["close"])
                if not df_htf.empty:
                    htf_vals = cls._rolling_vwap(df_htf, htf_win)
                    htf_s = pd.Series(htf_vals, index=df_htf.index)
                    out["vwap_1h"] = htf_s.reindex(out.index, method="ffill").bfill().to_numpy(dtype=float)
                else:
                    out["vwap_1h"] = out["vwap"]
            except Exception:
                out["vwap_1h"] = out["vwap"]
        else:
            out["vwap_1h"] = out["vwap"]

        # Causal Renko state assigned at each renko_timeframe bucket's close.
        if n >= 2:
            if isinstance(out.index, pd.DatetimeIndex):
                bucket_keys = out.index.floor(renko_tf)
                buckets = []
                cur_key = None
                for i in range(n):
                    k = bucket_keys[i]
                    hi = float(out["high"].iloc[i])
                    lo = float(out["low"].iloc[i])
                    cl = float(out["close"].iloc[i])
                    if cur_key is None or k != cur_key:
                        cur_key = k
                        buckets.append({"high": hi, "low": lo, "close": cl, "last_idx": i})
                    else:
                        b = buckets[-1]
                        if np.isfinite(hi):
                            b["high"] = max(b["high"], hi)
                        if np.isfinite(lo):
                            b["low"] = min(b["low"], lo)
                        if np.isfinite(cl):
                            b["close"] = cl
                        b["last_idx"] = i
            else:
                buckets = [
                    {
                        "high": float(out["high"].iloc[i]),
                        "low": float(out["low"].iloc[i]),
                        "close": float(out["close"].iloc[i]),
                        "last_idx": i,
                    }
                    for i in range(n)
                ]
            if len(buckets) >= 2:
                h_arr = np.array([b["high"] for b in buckets], dtype=float)
                l_arr = np.array([b["low"] for b in buckets], dtype=float)
                c_arr = np.array([b["close"] for b in buckets], dtype=float)
                trs = np.maximum(
                    h_arr[1:] - l_arr[1:],
                    np.maximum(np.abs(h_arr[1:] - c_arr[:-1]), np.abs(l_arr[1:] - c_arr[:-1])),
                )
                trs_finite = trs[np.isfinite(trs)]
                brick = float(np.median(trs_finite)) * mult if len(trs_finite) else 1.0
                if not np.isfinite(brick) or brick <= 0:
                    brick = max(1e-6, float(np.nanstd(c_arr)) * 0.1 or 1.0)
                b_low = float(c_arr[0])
                b_high = b_low + brick
                b_dir = 1
                streak = 1
                brick_id = 0
                r_dirs = np.ones(n, dtype=int)
                r_streaks = np.ones(n, dtype=int)
                r_ids = np.zeros(n, dtype=int)
                r_lows = np.full(n, b_low, dtype=float)
                r_highs = np.full(n, b_high, dtype=float)
                prev_last = 0
                for idx_b in range(1, len(buckets)):
                    last_i = buckets[idx_b]["last_idx"]
                    for fill_i in range(prev_last, last_i):
                        r_dirs[fill_i] = b_dir
                        r_streaks[fill_i] = streak
                        r_ids[fill_i] = brick_id
                        r_lows[fill_i] = b_low
                        r_highs[fill_i] = b_high
                    px = float(c_arr[idx_b])
                    if np.isfinite(px):
                        if b_dir == 1:
                            if px >= b_high + brick:
                                steps = int((px - b_high) // brick)
                                b_low += steps * brick
                                b_high += steps * brick
                                streak += steps
                                brick_id += steps
                            elif px <= b_low - brick:
                                steps = int((b_low - px) // brick)
                                b_high = b_low
                                b_low = b_high - steps * brick
                                b_dir = -1
                                streak = steps
                                brick_id += steps
                        else:
                            if px <= b_low - brick:
                                steps = int((b_low - px) // brick)
                                b_high -= steps * brick
                                b_low -= steps * brick
                                streak += steps
                                brick_id += steps
                            elif px >= b_high + brick:
                                steps = int((px - b_high) // brick)
                                b_low = b_high
                                b_high = b_low + steps * brick
                                b_dir = 1
                                streak = steps
                                brick_id += steps
                    r_dirs[last_i] = b_dir
                    r_streaks[last_i] = streak
                    r_ids[last_i] = brick_id
                    r_lows[last_i] = b_low
                    r_highs[last_i] = b_high
                    prev_last = last_i
                for fill_i in range(prev_last, n):
                    r_dirs[fill_i] = b_dir
                    r_streaks[fill_i] = streak
                    r_ids[fill_i] = brick_id
                    r_lows[fill_i] = b_low
                    r_highs[fill_i] = b_high
                out["renko_dir"] = r_dirs
                out["renko_streak"] = r_streaks
                out["renko_brick_id"] = r_ids
                out["renko_low"] = r_lows
                out["renko_high"] = r_highs
                out.attrs["renko_brick_size"] = brick
            else:
                out["renko_dir"] = 1
                out["renko_streak"] = 1
                out["renko_brick_id"] = 0
                out["renko_low"] = out["close"]
                out["renko_high"] = out["close"]
                out.attrs["renko_brick_size"] = 1.0
        else:
            out["renko_dir"] = 1
            out["renko_streak"] = 1
            out["renko_brick_id"] = 0
            out["renko_low"] = out["close"]
            out["renko_high"] = out["close"]
            out.attrs["renko_brick_size"] = 1.0

        cur_renko = out["renko_dir"].to_numpy(dtype=int)
        cur_streak = out["renko_streak"].to_numpy(dtype=int)
        prev_renko = pd.Series(cur_renko).shift(1).fillna(cur_renko[0]).to_numpy(dtype=int)
        prev_streak = pd.Series(cur_streak).shift(1).fillna(cur_streak[0]).to_numpy(dtype=int)

        renko_up = (cur_renko == 1) & (cur_streak >= ent_b)
        renko_dn = (cur_renko == -1) & (cur_streak >= ent_b)
        prev_up = (prev_renko == 1) & (prev_streak >= ent_b)
        prev_dn = (prev_renko == -1) & (prev_streak >= ent_b)
        renko_flip_up = renko_up & (~prev_up)
        renko_flip_dn = renko_dn & (~prev_dn)

        above_htf = out["close"] > out["vwap_1h"]
        below_htf = out["close"] < out["vwap_1h"]
        prev_close = out["close"].shift(1)
        prev_htf = out["vwap_1h"].shift(1)
        cross_above_htf = above_htf & (prev_close <= prev_htf)
        cross_below_htf = below_htf & (prev_close >= prev_htf)

        buy_cond = (renko_flip_up & above_htf) | (renko_up & cross_above_htf)
        sell_cond = (renko_flip_dn & below_htf) | (renko_dn & cross_below_htf)

        # Anti-chase filter: an entry that is already extended far beyond the HTF
        # VWAP has poor forward returns (buying tops / selling bottoms). Require
        # the price to be within ``max_entry_dist_bricks`` bricks of the VWAP.
        brick_size = float(out.attrs.get("renko_brick_size") or 1.0)
        max_dist = float(max_entry_dist_bricks or 0.0)
        if max_dist > 0 and brick_size > 0:
            dist_long = (out["close"] - out["vwap_1h"]) / brick_size
            dist_short = (out["vwap_1h"] - out["close"]) / brick_size
            buy_cond = buy_cond & (dist_long <= max_dist)
            sell_cond = sell_cond & (dist_short <= max_dist)

        out["buy_signal"] = np.where(buy_cond, out["close"], np.nan)
        out["sell_signal"] = np.where(sell_cond, out["close"], np.nan)
        out["exit_long_signal"] = (cur_renko == -1) & (cur_streak >= ext_b)
        out["exit_short_signal"] = (cur_renko == 1) & (cur_streak >= ext_b)
        out["slope"] = np.where(cur_renko >= 0, "positive", "negative")
        out["degree"] = np.where(cur_renko >= 0, cur_streak * 15.0, -cur_streak * 15.0)
        return out

    @staticmethod
    def _step_exit(
        side: str,
        row: pd.Series,
        state: Dict[str, Any],
        brick_size: float,
        exit_bricks: int = 1,
        breakeven_wait_min: int = 0,
        breakeven_min_bricks: float = 0.25,
        stop_loss_bricks: float = 0.0,
        tp_atr_mult: float = 0.0,
        sl_atr_mult: float = 0.0,
        profit_arm_bricks: float = 0.0,
        profit_giveback_bricks: float = 0.0,
        vol_stop_distance: float = 0.0,
    ) -> Tuple[Optional[str], str]:
        close_p = float(row["close"])
        rd = int(row.get("renko_dir", 1))
        st = int(row.get("renko_streak", 1))
        entry_p = state.get("entry_price")
        entry_ts = state.get("entry_time")
        entry_atr = float(state.get("entry_atr") or row.get("atr") or 0.0)
        cur_ts = row.name

        vol_stop = float(vol_stop_distance or 0.0)
        if entry_p is not None:
            ep = float(entry_p)
            if entry_atr > 0:
                if float(sl_atr_mult or 0.0) > 0:
                    # Widen the stop to the volatility budget so normal daily
                    # noise cannot stop the trade out prematurely.
                    sl_dist = max(float(sl_atr_mult) * entry_atr, vol_stop)
                    sl_px = ep - sl_dist if side == "LONG" else ep + sl_dist
                    if (side == "LONG" and close_p <= sl_px) or (side == "SHORT" and close_p >= sl_px):
                        sig = "BUYCLOSE" if side == "LONG" else "SELLCLOSE"
                        return (sig, f"Renko ATR SL ({sl_atr_mult:.1f}×ATR) at ${close_p:,.2f}")
                if float(tp_atr_mult or 0.0) > 0:
                    tp_px = ep + float(tp_atr_mult) * entry_atr if side == "LONG" else ep - float(tp_atr_mult) * entry_atr
                    if (side == "LONG" and close_p >= tp_px) or (side == "SHORT" and close_p <= tp_px):
                        sig = "BUYCLOSE" if side == "LONG" else "SELLCLOSE"
                        return (sig, f"Renko ATR TP ({tp_atr_mult:.1f}×ATR) at ${close_p:,.2f}")

        if entry_p is not None and brick_size > 0:
            ep = float(entry_p)
            if float(stop_loss_bricks or 0.0) > 0:
                sl_dist = max(float(stop_loss_bricks) * brick_size, vol_stop)
                if side == "LONG" and close_p <= ep - sl_dist:
                    return ("BUYCLOSE", f"Renko Hard SL ({stop_loss_bricks:.1f}b) at ${close_p:,.2f}")
                if side == "SHORT" and close_p >= ep + sl_dist:
                    return ("SELLCLOSE", f"Renko Hard SL ({stop_loss_bricks:.1f}b) at ${close_p:,.2f}")

            be_min = int(breakeven_wait_min or 0)
            if be_min > 0 and entry_ts is not None and isinstance(cur_ts, pd.Timestamp):
                age_min = (cur_ts - pd.Timestamp(entry_ts)).total_seconds() / 60.0
                fav = (close_p - ep) if side == "LONG" else (ep - close_p)
                if age_min >= be_min and fav > float(breakeven_min_bricks or 0.0) * brick_size:
                    state["be_armed"] = True
            if state.get("be_armed"):
                if side == "LONG" and close_p <= ep:
                    return ("BUYCLOSE", f"Renko Breakeven Exit at ${close_p:,.2f}")
                if side == "SHORT" and close_p >= ep:
                    return ("SELLCLOSE", f"Renko Breakeven Exit at ${close_p:,.2f}")

            # Profit lock: once price has travelled ``profit_arm_bricks`` bricks in
            # our favour, trail a stop ``profit_giveback_bricks`` behind the best
            # close so a winning trade is closed before it gives the profit back.
            arm_b = float(profit_arm_bricks or 0.0)
            giveback_b = float(profit_giveback_bricks or 0.0)
            if arm_b > 0 and giveback_b > 0:
                if side == "LONG":
                    peak = max(float(state.get("profit_peak", ep)), close_p)
                    state["profit_peak"] = peak
                    if peak - ep >= arm_b * brick_size:
                        state["profit_armed"] = True
                    if state.get("profit_armed"):
                        lock_px = peak - giveback_b * brick_size
                        if close_p <= lock_px:
                            return (
                                "BUYCLOSE",
                                f"Renko Profit Lock ({giveback_b:.2f}b off peak ${peak:,.2f}) at ${close_p:,.2f}",
                            )
                else:
                    trough = min(float(state.get("profit_trough", ep)), close_p)
                    state["profit_trough"] = trough
                    if ep - trough >= arm_b * brick_size:
                        state["profit_armed"] = True
                    if state.get("profit_armed"):
                        lock_px = trough + giveback_b * brick_size
                        if close_p >= lock_px:
                            return (
                                "SELLCLOSE",
                                f"Renko Profit Lock ({giveback_b:.2f}b off trough ${trough:,.2f}) at ${close_p:,.2f}",
                            )

        ext_b = max(1, int(exit_bricks or 1))
        if side == "LONG" and rd == -1 and st >= ext_b:
            return ("BUYCLOSE", f"Renko Exit: flipped red ({st}b) at ${close_p:,.2f}")
        if side == "SHORT" and rd == 1 and st >= ext_b:
            return ("SELLCLOSE", f"Renko Exit: flipped green ({st}b) at ${close_p:,.2f}")
        return None, ""

    @staticmethod
    def _pandas_floor_freq(interval: str) -> str:
        """Convert a Binance interval (1m/5m/1h/1d) to a pandas floor frequency."""
        iv = str(interval).strip()
        if iv.endswith("m"):
            return iv[:-1] + "min"
        if iv.endswith("d"):
            return iv[:-1] + "D"
        if iv.endswith("w"):
            return iv[:-1] + "W"
        return iv

    @classmethod
    def evaluate_latest_signal(
        cls,
        df: pd.DataFrame,
        renko_timeframe: str = "15min",
        brick_multiplier: float = 2.0,
        entry_bricks: int = 2,
        exit_bricks: int = 1,
        htf_vwap_timeframe: str = "15min",
        htf_vwap_window: int = 18,
        entry_vwap_window: int = 18,
        breakeven_wait_min: int = 0,
        breakeven_min_bricks: float = 0.25,
        stop_loss_bricks: float = 0.0,
        tp_atr_mult: float = 0.0,
        sl_atr_mult: float = 0.0,
        profit_arm_bricks: float = 0.0,
        profit_giveback_bricks: float = 0.0,
        vol_stop_distance: float = 0.0,
        open_side: Optional[str] = None,
        open_notes: str = "",
        open_entry_time: Optional[Any] = None,
        open_entry_price: Optional[float] = None,
        df_1m: Optional[pd.DataFrame] = None,
        interval: Optional[str] = None,
        max_entry_dist_bricks: float = 0.0,
    ) -> Dict[str, Any]:
        """Evaluate the latest signal for live/paper bot execution."""
        if len(df) < 20:
            raise ValueError("Need at least 20 candles for Renko evaluation.")

        # Only evaluate fully closed candles. The WebSocket cache keeps the
        # currently forming candle as the last row and mutates it every tick, so
        # trading on it lets a brick flip mid-candle (e.g. SELL then SELLCLOSE on
        # the same candle). Drop any row that belongs to the in-progress candle.
        if interval and isinstance(df.index, pd.DatetimeIndex):
            try:
                cutoff = pd.Timestamp.now(tz="UTC").floor(cls._pandas_floor_freq(interval))
                closed = df[df.index < cutoff]
                if len(closed) >= 20:
                    df = closed
            except Exception:
                pass

        df_calc = cls.prepare_dataframe(
            to_heikin_ashi(df),
            renko_timeframe=renko_timeframe,
            brick_multiplier=brick_multiplier,
            entry_bricks=entry_bricks,
            exit_bricks=exit_bricks,
            htf_vwap_timeframe=htf_vwap_timeframe,
            htf_vwap_window=htf_vwap_window,
            entry_vwap_window=entry_vwap_window,
            df_1m=df_1m,
            max_entry_dist_bricks=max_entry_dist_bricks,
        )
        # Renko/VWAP/ATR indicators are built from Heikin-Ashi candles, but the
        # actual entry, exit and stop checks must use the real traded OHLC.
        if len(df_calc) == len(df):
            for _col in ("open", "high", "low", "close"):
                df_calc[_col] = df[_col].to_numpy(dtype=float)
        brick = float(df_calc.attrs.get("renko_brick_size") or 1.0)
        row = df_calc.iloc[-1]
        close_p = float(row["close"])
        # Signals/indicators are computed on Heikin-Ashi candles, but orders fill
        # at the real market price. Record/execute at the raw close, not the HA
        # close ((O+H+L+C)/4), so paper/demo entries and PnL match the market.
        raw_close = close_p
        v_htf = float(row["vwap_1h"])
        rd = int(row["renko_dir"])
        st = int(row["renko_streak"])
        signal = "HOLD"
        reason = f"Renko({renko_timeframe}) {'GREEN' if rd == 1 else 'RED'} {st}b | Close ${close_p:,.2f} vs {htf_vwap_timeframe} VWAP ${v_htf:,.2f}"

        if open_side in ("LONG", "SHORT"):
            entry_atr = float(row.get("atr") or 0.0)
            if open_entry_time is not None and isinstance(df_calc.index, pd.DatetimeIndex):
                try:
                    hist_pre = df_calc.loc[df_calc.index >= pd.Timestamp(open_entry_time)]
                    if not hist_pre.empty:
                        entry_atr = float(hist_pre.iloc[0].get("atr") or entry_atr)
                except Exception:
                    pass
            state: Dict[str, Any] = {
                "entry_price": open_entry_price,
                "entry_time": open_entry_time,
                "entry_atr": entry_atr,
            }
            missed_sig: Optional[str] = None
            missed_reason: str = ""
            if open_entry_time is not None and isinstance(df_calc.index, pd.DatetimeIndex):
                try:
                    start_ts = pd.Timestamp(open_entry_time)
                    hist = df_calc.loc[df_calc.index > start_ts]
                    for _, h_row in hist.iloc[:-1].iterrows():
                        m_sig, m_reason = cls._step_exit(
                            open_side, h_row, state, brick,
                            exit_bricks=exit_bricks,
                            breakeven_wait_min=breakeven_wait_min,
                            breakeven_min_bricks=breakeven_min_bricks,
                            stop_loss_bricks=stop_loss_bricks,
                            tp_atr_mult=tp_atr_mult,
                            sl_atr_mult=sl_atr_mult,
                            profit_arm_bricks=profit_arm_bricks,
                            profit_giveback_bricks=profit_giveback_bricks,
                            vol_stop_distance=vol_stop_distance,
                        )
                        if m_sig and missed_sig is None:
                            missed_sig = m_sig
                            missed_reason = m_reason
                except Exception:
                    pass
            exit_sig, exit_reason = cls._step_exit(
                open_side, row, state, brick,
                exit_bricks=exit_bricks,
                breakeven_wait_min=breakeven_wait_min,
                breakeven_min_bricks=breakeven_min_bricks,
                stop_loss_bricks=stop_loss_bricks,
                tp_atr_mult=tp_atr_mult,
                sl_atr_mult=sl_atr_mult,
                profit_arm_bricks=profit_arm_bricks,
                profit_giveback_bricks=profit_giveback_bricks,
                vol_stop_distance=vol_stop_distance,
            )
            if exit_sig:
                signal = exit_sig
                reason = exit_reason
            elif missed_sig:
                signal = missed_sig
                reason = f"Missed Close Catch-Up: {missed_reason}"
        else:
            if not pd.isna(row["buy_signal"]):
                signal = "BUY"
                reason = f"Renko BUY ({renko_timeframe} {st}b green > {htf_vwap_timeframe} VWAP ${v_htf:,.2f}) @ ${close_p:,.2f}"
            elif not pd.isna(row["sell_signal"]):
                signal = "SELL"
                reason = f"Renko SELL ({renko_timeframe} {st}b red < {htf_vwap_timeframe} VWAP ${v_htf:,.2f}) @ ${close_p:,.2f}"

        # The Renko exit engine manages profit with the brick profit-lock, not a
        # fixed TP, so do not store a hard target that is never enforced.
        target_distance = None
        stop_distance = None
        if signal in ("BUY", "SELL"):
            candidates = [float(vol_stop_distance or 0.0)]
            entry_atr = float(row.get("atr") or 0.0)
            if float(sl_atr_mult or 0.0) > 0 and entry_atr > 0:
                candidates.append(float(sl_atr_mult) * entry_atr)
            if float(stop_loss_bricks or 0.0) > 0 and brick > 0:
                candidates.append(float(stop_loss_bricks) * brick)
            stop_distance = max(candidates) or None

        return {
            "signal": signal,
            "reason": reason,
            "price": raw_close,
            "stop_distance": stop_distance,
            "target_distance": target_distance,
            "fast_ema": None,
            "slow_ema": None,
            "details": {
                "strategy": "renko",
                "renko_timeframe": renko_timeframe,
                "renko_dir": int(rd),
                "renko_streak": int(st),
                "renko_brick_size": float(brick),
                "vwap_1h": None if pd.isna(v_htf) else float(v_htf),
                "htf_vwap_timeframe": htf_vwap_timeframe,
                "entry_bricks": int(entry_bricks),
                "exit_bricks": int(exit_bricks),
                "max_entry_dist_bricks": float(max_entry_dist_bricks or 0.0),
                "vol_stop_distance": float(vol_stop_distance or 0.0),
                "is_intrabar_exit": signal in ("BUYCLOSE", "SELLCLOSE"),
            },
            "active_price": raw_close,
            "latest_price": float(df["close"].iloc[-1]),
            "vwap_1h": v_htf,
            "renko_dir": rd,
            "renko_streak": st,
            "renko_brick_size": brick,
            "is_intrabar_exit": signal in ("BUYCLOSE", "SELLCLOSE"),
            "timestamp": row.name.isoformat() if hasattr(row.name, "isoformat") else str(row.name),
        }

    @classmethod
    def run_backtest(
        cls,
        df: pd.DataFrame,
        symbol: str = "",
        renko_timeframe: str = "15min",
        brick_multiplier: float = 2.0,
        entry_bricks: int = 2,
        exit_bricks: int = 1,
        htf_vwap_timeframe: str = "15min",
        htf_vwap_window: int = 18,
        entry_vwap_window: int = 18,
        breakeven_wait_min: int = 0,
        breakeven_min_bricks: float = 0.25,
        stop_loss_bricks: float = 0.0,
        tp_atr_mult: float = 0.0,
        sl_atr_mult: float = 0.0,
        profit_arm_bricks: float = 0.0,
        profit_giveback_bricks: float = 0.0,
        qty: float = 1.0,
        fee_pct: float = 0.0005,
        chart_tail_n: int = 10000,
        df_1m: Optional[pd.DataFrame] = None,
        max_entry_dist_bricks: float = 0.0,
        vol_stop_distance: float = 0.0,
    ) -> Dict[str, Any]:
        """Run a backtest of the Ai Renko + HTF VWAP strategy."""
        if len(df) < 20:
            raise ValueError("Need at least 20 candles to run Renko backtest.")

        df_calc = cls.prepare_dataframe(
            to_heikin_ashi(df),
            renko_timeframe=renko_timeframe,
            brick_multiplier=brick_multiplier,
            entry_bricks=entry_bricks,
            exit_bricks=exit_bricks,
            htf_vwap_timeframe=htf_vwap_timeframe,
            htf_vwap_window=htf_vwap_window,
            entry_vwap_window=entry_vwap_window,
            df_1m=df_1m,
            max_entry_dist_bricks=max_entry_dist_bricks,
        )
        # Keep Heikin-Ashi indicators but use real OHLC for fills and PnL,
        # matching the live execution path.
        if len(df_calc) == len(df):
            for _col in ("open", "high", "low", "close"):
                df_calc[_col] = df[_col].to_numpy(dtype=float)
        brick = float(df_calc.attrs.get("renko_brick_size") or 1.0)

        open_pos: Optional[Dict[str, Any]] = None
        last_exit_brick_id: Optional[int] = None
        trades: List[Dict[str, Any]] = []
        signals: List[Dict[str, Any]] = []
        cum_pnl = 0.0
        peak_pnl = 0.0
        max_dd = 0.0
        trade_seq = 0

        for i in range(1, len(df_calc)):
            row = df_calc.iloc[i]
            close_p = float(row["close"])
            cur_brick_id = int(row.get("renko_brick_id", i))
            ts = row.name
            ts_iso = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)

            if open_pos is not None:
                exit_sig, exit_reason = cls._step_exit(
                    open_pos["side"], row, open_pos, brick,
                    exit_bricks=exit_bricks,
                    breakeven_wait_min=breakeven_wait_min,
                    breakeven_min_bricks=breakeven_min_bricks,
                    stop_loss_bricks=stop_loss_bricks,
                    tp_atr_mult=tp_atr_mult,
                    sl_atr_mult=sl_atr_mult,
                    profit_arm_bricks=profit_arm_bricks,
                    profit_giveback_bricks=profit_giveback_bricks,
                    vol_stop_distance=vol_stop_distance,
                )
                if exit_sig:
                    ep = float(open_pos["entry_price"])
                    gross = (close_p - ep) * qty if open_pos["side"] == "LONG" else (ep - close_p) * qty
                    fees = (ep + close_p) * qty * fee_pct
                    net = gross - fees
                    cum_pnl += net
                    peak_pnl = max(peak_pnl, cum_pnl)
                    max_dd = max(max_dd, peak_pnl - cum_pnl)
                    open_pos.update({
                        "status": "CLOSED",
                        "exit_time": ts_iso,
                        "exit_price": round(close_p, 6),
                        "pnl": round(net, 2),
                        "is_win": net > 0,
                        "exit_reason": exit_reason,
                    })
                    trades.append(open_pos)
                    signals.append({
                        "time": ts_iso,
                        "signal": exit_sig,
                        "price": round(close_p, 6),
                        "reason": exit_reason,
                        "pnl": round(net, 2),
                    })
                    open_pos = None
                    last_exit_brick_id = cur_brick_id

            if open_pos is None and cur_brick_id != last_exit_brick_id:
                if not pd.isna(row["buy_signal"]):
                    trade_seq += 1
                    reason = f"Renko BUY ({renko_timeframe} {int(row['renko_streak'])}b green > {htf_vwap_timeframe} VWAP)"
                    open_pos = {
                        "id": trade_seq,
                        "side": "LONG",
                        "status": "OPEN",
                        "entry_time": ts_iso,
                        "entry_price": round(close_p, 6),
                        "entry_atr": float(row.get("atr") or 0.0),
                        "exit_time": None,
                        "exit_price": None,
                        "pnl": None,
                        "is_win": None,
                        "reason": reason,
                        "qty": qty,
                    }
                    signals.append({"time": ts_iso, "signal": "BUY", "price": round(close_p, 6), "reason": reason})
                elif not pd.isna(row["sell_signal"]):
                    trade_seq += 1
                    reason = f"Renko SELL ({renko_timeframe} {int(row['renko_streak'])}b red < {htf_vwap_timeframe} VWAP)"
                    open_pos = {
                        "id": trade_seq,
                        "side": "SHORT",
                        "status": "OPEN",
                        "entry_time": ts_iso,
                        "entry_price": round(close_p, 6),
                        "entry_atr": float(row.get("atr") or 0.0),
                        "exit_time": None,
                        "exit_price": None,
                        "pnl": None,
                        "is_win": None,
                        "reason": reason,
                        "qty": qty,
                    }
                    signals.append({"time": ts_iso, "signal": "SELL", "price": round(close_p, 6), "reason": reason})

        if open_pos is not None:
            trades.append(open_pos)

        closed_trades = [t for t in trades if t["status"] == "CLOSED"]
        wins = sum(1 for t in closed_trades if t["is_win"])
        losses = len(closed_trades) - wins
        win_rate = round((wins / len(closed_trades) * 100.0), 1) if closed_trades else 0.0
        chart_df = df_calc.tail(chart_tail_n)
        raw_tail = df.tail(len(chart_df))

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
                "qty": qty,
            },
            "chart": {
                "bot_id": 0,
                "strategy": "renko",
                "account_name": "Backtest (Renko)",
                "market": "futures",
                "symbol": symbol,
                "interval": "",
                "renko_timeframe": renko_timeframe,
                "renko_brick_size": brick,
                "renko_init": {
                    "low": float(chart_df["renko_low"].iloc[0]),
                    "high": float(chart_df["renko_high"].iloc[0]),
                    "dir": int(chart_df["renko_dir"].iloc[0]),
                } if len(chart_df) > 0 else None,
                "timestamps": [ts.isoformat() for ts in chart_df.index],
                "unix_times": [int(ts.timestamp()) for ts in chart_df.index],
                "open": [float(v) for v in chart_df["open"]],
                "high": [float(v) for v in chart_df["high"]],
                "low": [float(v) for v in chart_df["low"]],
                "close": [float(v) for v in chart_df["close"]],
                "raw_open": [float(v) for v in raw_tail["open"]],
                "raw_high": [float(v) for v in raw_tail["high"]],
                "raw_low": [float(v) for v in raw_tail["low"]],
                "raw_close": [float(v) for v in raw_tail["close"]],
                "stddev_bands": {
                    "middle": [float(v) for v in chart_df["vwap"]],
                    "vwap": [float(v) for v in chart_df["vwap"]],
                    "vwap_1h": [float(v) for v in chart_df["vwap_1h"]],
                },
                "slope_series": [str(v) for v in chart_df["slope"]],
                "degree_series": [round(float(v), 2) for v in chart_df["degree"]],
                "pivots": [],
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
