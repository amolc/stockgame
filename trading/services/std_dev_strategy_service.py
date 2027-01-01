"""
Standard Deviation Linear Regression Channel Strategy.
Ported from the user's legacy StandardDeviation class (pure NumPy/Pandas).
"""

from typing import Any, Dict, List, Optional, Tuple
import math
import numpy as np
import pandas as pd

from trading.services.heikin_ashi import to_heikin_ashi


# Cap on the entry-relative profit-guard arm distance. Tuned per-bot arm values
# can be several σ, which would let an open winner give back most of its move
# before the trail engages. A winner that travels this far in favour always arms.
ENTRY_ARM_CAP_SIGMA = 1.0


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

    @staticmethod
    def compute_adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
        """Wilder's Average Directional Index (14) on the given OHLC frame."""
        period = max(2, int(period or 14))
        high = df["high"]
        low = df["low"]
        close = df["close"]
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
        adx = dx.ewm(alpha=alpha, adjust=False, min_periods=period).mean()
        return adx.fillna(0.0)

    @classmethod
    def prepare_dataframe(
        cls,
        df: pd.DataFrame,
        deviation_factor: float = 1.4,
        chunk_size: int = 500,
        vwap_window: int = 21,
        rolling: bool = True,
        min_degree: float = 45.0,
        use_slope: bool = True,
        slope_lookback: int = 50,
        entry_vwap_window: Optional[int] = None,
        exit_vwap_window: int = 9,
        entry_confirm_bars: int = 1,
        exit_confirm_bars: int = 1,
        exit_body_multiplier: float = 0.75,
        htf_vwap_timeframe: str = "1h",
        vwap_state_entry: bool = False,
        use_adx: bool = False,
        adx_threshold: float = 20.0,
        adx_period: int = 14,
        entry_buffer_sigma: float = 0.0,
        band_cross_sigma: float = 0.0,
        state_require_slope: bool = False,
    ) -> pd.DataFrame:
        """Compute regression bands, entry/exit VWAPs, and next-candle-confirmed signals."""
        n = len(df)
        if n == 0:
            return df.copy()

        out = df.copy()
        entry_window = max(1, int(entry_vwap_window or vwap_window or 21))
        exit_window = max(1, int(exit_vwap_window or 9))

        def _rolling_vwap(window: int) -> np.ndarray:
            typ_price = (out["high"] + out["low"] + out["close"] + out["open"]) / 4.0
            cum_vol = out["volume"].rolling(window=window, min_periods=1).sum()
            cum_pv = (typ_price * out["volume"]).rolling(window=window, min_periods=1).sum()
            return np.where(cum_vol > 0, cum_pv / cum_vol, out["close"])

        out["vwap"] = _rolling_vwap(entry_window)
        out["exit_vwap"] = _rolling_vwap(exit_window)
        if isinstance(out.index, pd.DatetimeIndex) and len(out) > 0:
            try:
                df_1h = out.resample(htf_vwap_timeframe).agg({
                    "open": "first",
                    "high": "max",
                    "low": "min",
                    "close": "last",
                    "volume": "sum",
                }).dropna(subset=["close"])
                if not df_1h.empty:
                    typ_1h = (df_1h["high"] + df_1h["low"] + df_1h["close"] + df_1h["open"]) / 4.0
                    vol_1h = df_1h["volume"].rolling(window=entry_window, min_periods=1).sum()
                    pv_1h = (typ_1h * df_1h["volume"]).rolling(window=entry_window, min_periods=1).sum()
                    vwap_1h_s = pd.Series(
                        np.where(vol_1h > 0, pv_1h / vol_1h, df_1h["close"]),
                        index=df_1h.index,
                    )
                    out["vwap_1h"] = vwap_1h_s.reindex(out.index, method="ffill").bfill().to_numpy(dtype=float)
                else:
                    out["vwap_1h"] = out["vwap"]
            except Exception:
                out["vwap_1h"] = out["vwap"]
        else:
            out["vwap_1h"] = out["vwap"]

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

            slope_win = max(2, int(slope_lookback or 50))
            for i in range(n):
                start = max(0, i - chunk_size + 1)
                y_spread = spread_arr[start : i + 1]
                if len(y_spread) >= 2:
                    dev_val = float(y_spread.std(ddof=1)) * float(deviation_factor)
                else:
                    dev_val = 0.0

                s_start = max(0, i - slope_win + 1)
                y_price = closes[s_start : i + 1]
                w = len(y_price)
                if w >= 2:
                    x = np.arange(1, w + 1, dtype=float)
                    mean_x = (w + 1) * 0.5
                    denom = w * (w * w - 1.0) / 12.0
                    mean_y = float(y_price.mean())
                    slope = float(np.dot(x - mean_x, y_price - mean_y) / denom) if denom > 0 else 0.0
                else:
                    slope = 0.0
                    mean_y = float(y_price[0]) if w else 0.0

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

        # Candle body strength used by the reversal exit ("strong" reversal candle).
        out["body"] = (out["close"] - out["open"]).abs()
        out["body_avg"] = out["body"].rolling(window=14, min_periods=1).mean()

        # ADX trend-strength filter (only enter when ADX >= threshold).
        out["adx"] = cls.compute_adx(out, period=int(adx_period or 14)).to_numpy(dtype=float)
        adx_ok = (out["adx"] >= float(adx_threshold)) if use_adx else pd.Series(True, index=out.index)

        prev_close = out["close"].shift(1)
        prev_vwap = out["vwap"].shift(1)
        prev_exit_vwap = out["exit_vwap"].shift(1)
        is_green = out["close"] > out["open"]
        is_red = out["close"] < out["open"]

        entry_confirm = max(0, int(entry_confirm_bars or 0))
        exit_confirm = max(0, int(exit_confirm_bars or 0))

        cross_above_vwap = (out["close"] > out["vwap"]) & (prev_close <= prev_vwap) & is_green
        cross_below_vwap = (out["close"] < out["vwap"]) & (prev_close >= prev_vwap) & is_red
        if entry_confirm > 0:
            buy_confirm = cross_above_vwap.shift(entry_confirm).fillna(False) & (out["close"] > out["vwap"]) & is_green
            sell_confirm = cross_below_vwap.shift(entry_confirm).fillna(False) & (out["close"] < out["vwap"]) & is_red
        else:
            buy_confirm = cross_above_vwap
            sell_confirm = cross_below_vwap

        cross_above_exit = (out["close"] > out["exit_vwap"]) & (prev_close <= prev_exit_vwap) & is_green
        cross_below_exit = (out["close"] < out["exit_vwap"]) & (prev_close >= prev_exit_vwap) & is_red
        if exit_confirm > 0:
            exit_long = cross_below_exit.shift(exit_confirm).fillna(False) & (out["close"] < out["exit_vwap"]) & is_red
            exit_short = cross_above_exit.shift(exit_confirm).fillna(False) & (out["close"] > out["exit_vwap"]) & is_green
        else:
            exit_long = cross_below_exit
            exit_short = cross_above_exit

        if use_slope:
            pos_trend = (out["slope"] == "positive") & (out["degree"] >= float(min_degree))
            neg_trend = (out["slope"] == "negative") & (out["degree"] <= -float(min_degree))
        else:
            pos_trend = pd.Series(True, index=out.index)
            neg_trend = pd.Series(True, index=out.index)

        above_1h = out["close"] > out["vwap_1h"]
        below_1h = out["close"] < out["vwap_1h"]

        if vwap_state_entry:
            # Decision is driven purely by VWAP state: no slope and no fresh cross
            # requirement. Enter when price is on the correct side of BOTH the
            # rolling entry VWAP and the HTF (e.g. 15m) VWAP.
            buy_state = (out["close"] > out["vwap"]) & above_1h & adx_ok
            sell_state = (out["close"] < out["vwap"]) & below_1h & adx_ok
            if state_require_slope:
                buy_state = buy_state & (out["slope"] == "positive")
                sell_state = sell_state & (out["slope"] == "negative")
        else:
            buy_state = pos_trend & buy_confirm & above_1h & adx_ok
            sell_state = neg_trend & sell_confirm & below_1h & adx_ok

        # Band-crossover entry: only enter when price breaks a ±kσ band in the
        # trend direction (higher-conviction, far fewer trades than state entry).
        if band_cross_sigma and float(band_cross_sigma) > 0:
            kk = float(band_cross_sigma)
            up_b = out["vwap"] + kk * out["deviation"]
            lo_b = out["vwap"] - kk * out["deviation"]
            pc = out["close"].shift(1)
            pu = up_b.shift(1)
            plo = lo_b.shift(1)
            cross_up = (out["close"] > up_b) & (pc <= pu) & is_green
            cross_dn = (out["close"] < lo_b) & (pc >= plo) & is_red
            buy_state = cross_up & above_1h & adx_ok
            sell_state = cross_dn & below_1h & adx_ok

        # Deadband: require price to be at least entry_buffer_sigma * σ beyond the
        # entry VWAP so entries hugging the line (flat/choppy) are skipped.
        buf_mult = float(entry_buffer_sigma or 0.0)
        if buf_mult > 0:
            dist = out["close"] - out["vwap"]
            buf = out["deviation"].fillna(0.0) * buf_mult
            buy_state = buy_state & (dist >= buf)
            sell_state = sell_state & (-dist >= buf)

        out["buy_signal"] = np.where(buy_state, out["close"], np.nan)
        out["sell_signal"] = np.where(sell_state, out["close"], np.nan)
        out["exit_long_signal"] = exit_long.fillna(False)
        out["exit_short_signal"] = exit_short.fillna(False)
        out["entry_vwap_window"] = entry_window
        out["exit_vwap_window"] = exit_window
        return out

    @staticmethod
    def _band_ladder_text(
        mid: float,
        u1: float,
        l1: float,
        u2: float,
        l2: float,
        close: float,
        sigma_pos: float,
    ) -> str:
        """Format the -2σ..+2σ ladder with the current close slotted into its band."""
        levels = [("-2σ", l2), ("-1σ", l1), ("Mid", mid), ("+1σ", u1), ("+2σ", u2)]
        parts: List[str] = []
        placed = False
        for label, value in levels:
            if not placed and close < value:
                parts.append(f"Close ${close:,.2f} ({sigma_pos:+.2f}σ)")
                placed = True
            parts.append(f"{label} ${value:,.2f}")
        if not placed:
            parts.append(f"Close ${close:,.2f} ({sigma_pos:+.2f}σ)")
        return " | ".join(parts)

    @staticmethod
    def _step_trailing_exit(
        side: str,
        row: pd.Series,
        state: Dict[str, Any],
        profit_lock_sigma: float = 1.25,
        profit_lock_gap_sigma: float = 0.75,
        stop_loss_sigma: float = 2.5,
        trail_sigma: float = 1.0,
        slope_decay_deg: float = 10.0,
        slope_exit_mid_confirm: bool = True,
    ) -> Tuple[Optional[str], str]:
        """Update trailing / profit-trail state and check exit for one closed candle.

        Profit trail: once a candle *closes* ``profit_lock_sigma`` σ in favour of
        the entry, the stop ratchets to ``peak_close - profit_lock_gap_sigma * σ``.
        The gap is deliberately wide (default 0.75σ) so a normal pullback does not
        close the trade for fees.

        Trend trail: a close beyond the ±2σ target also arms a trailing stop
        ``trail_sigma`` σ behind the highest (LONG) / lowest (SHORT) close.

        Slope decay: the entry-time slope angle is stored in
        ``state["entry_degree"]``. When the live angle decays by
        ``slope_decay_deg`` from that entry angle (LONG: degree <= entry - decay,
        SHORT: degree >= entry + decay), the trend is considered over and the
        trade is closed. Optionally require the close to be on the wrong side of
        VWAP as confirmation. This lets a trend trade survive normal noise
        instead of being stopped at the first 1.25σ wiggle.

        Stop loss: ``stop_loss_sigma`` is now a wide catastrophe stop measured
        from the entry price; the profit / trend trails normally overtake it.
        """
        close_p = float(row["close"])
        mid = float(row["middle"])
        u1 = float(row["upper"])
        l1 = float(row["lower"])
        u2 = float(row["uppertwo"])
        l2 = float(row["lowertwo"])
        dev = float(row["deviation"])
        slope_lbl = str(row.get("slope", ""))
        deg_val = float(row.get("degree", 0.0))
        slope_seg = f"slope={slope_lbl} (deg={deg_val:+.1f}°)" if slope_lbl else f"deg={deg_val:+.1f}°"
        entry_p = state.get("entry_price")
        entry_dev = float(state.get("entry_dev") or dev or 0.0)
        entry_deg_raw = state.get("entry_degree")
        entry_deg = float(entry_deg_raw) if entry_deg_raw is not None else None
        lock_size = float(profit_lock_sigma or 0.0)
        lock_gap = float(profit_lock_gap_sigma or 0.0)
        stop_size = float(stop_loss_sigma or 0.0)
        stop_seg = f" [SL {stop_size:.2f}σ]" if entry_p is not None and stop_size > 0 and entry_dev > 0 else ""
        trail_mult = float(trail_sigma if trail_sigma and trail_sigma > 0 else 1.0)
        decay = float(slope_decay_deg or 0.0)
        slope_exit_on = entry_deg is not None and decay > 0
        entry_deg_txt = f"{entry_deg:+.1f}°" if entry_deg is not None else "n/a"

        def _entry_stop(default_band: float) -> float:
            if entry_p is None or stop_size <= 0 or entry_dev <= 0:
                return default_band
            return (float(entry_p) - stop_size * entry_dev) if side == "LONG" else (float(entry_p) + stop_size * entry_dev)

        def _slope_decayed() -> bool:
            if not slope_exit_on:
                return False
            if side == "LONG":
                if deg_val > entry_deg - decay:
                    return False
                return (not slope_exit_mid_confirm) or close_p < mid
            if deg_val < entry_deg + decay:
                return False
            return (not slope_exit_mid_confirm) or close_p > mid

        if side == "LONG":
            if close_p >= u2 or state.get("trailing_active"):
                state["trailing_active"] = True
                state["peak_close"] = max(state.get("peak_close", close_p), close_p)
                candidate = state["peak_close"] - trail_mult * dev
                state["trail_stop"] = max(state.get("trail_stop", candidate), candidate)
            if entry_p is not None and lock_size > 0 and entry_dev > 0 and dev > 0:
                peak = max(state.get("profit_peak", float(entry_p)), close_p)
                state["profit_peak"] = peak
                if (peak - float(entry_p)) >= lock_size * entry_dev:
                    lock = peak - lock_gap * dev
                    state["lock_stop"] = max(state.get("lock_stop", lock), lock)
            lock_stop = state.get("lock_stop")
            trail_stop = state.get("trail_stop") if state.get("trailing_active") else None
            loss_stop = _entry_stop(l1)
            options = [("loss", loss_stop)]
            if trail_stop is not None:
                options.append(("trail", trail_stop))
            if lock_stop is not None:
                options.append(("profit", lock_stop))
            label, effective = max(options, key=lambda item: item[1])
            state["effective_label"] = label
            state["effective_stop"] = effective
            if close_p <= effective:
                if label == "profit":
                    return (
                        "BUYCLOSE",
                        f"StdDev Buy Profit Trail ({lock_gap:.2f}σ behind peak): {slope_seg} | Close (${close_p:,.2f}) <= Trail (${effective:,.2f})",
                    )
                if label == "trail":
                    return (
                        "BUYCLOSE",
                        f"StdDev Buy Trailing ({trail_mult:.2f}σ behind peak): {slope_seg} | Close (${close_p:,.2f}) <= Trail (${effective:,.2f})",
                    )
                return (
                    "BUYCLOSE",
                    f"StdDev Buy Loss{stop_seg}: {slope_seg} | Close (${close_p:,.2f}) <= Stop (${effective:,.2f})",
                )
            if _slope_decayed():
                return (
                    "BUYCLOSE",
                    f"StdDev Buy Slope Decay: entry {entry_deg_txt} -> now {deg_val:+.1f}° "
                    f"(>= {decay:.1f}° drop) | Close (${close_p:,.2f})",
                )
        elif side == "SHORT":
            if close_p <= l2 or state.get("trailing_active"):
                state["trailing_active"] = True
                state["peak_close"] = min(state.get("peak_close", close_p), close_p)
                candidate = state["peak_close"] + trail_mult * dev
                state["trail_stop"] = min(state.get("trail_stop", candidate), candidate)
            if entry_p is not None and lock_size > 0 and entry_dev > 0 and dev > 0:
                trough = min(state.get("profit_trough", float(entry_p)), close_p)
                state["profit_trough"] = trough
                if (float(entry_p) - trough) >= lock_size * entry_dev:
                    lock = trough + lock_gap * dev
                    state["lock_stop"] = min(state.get("lock_stop", lock), lock)
            lock_stop = state.get("lock_stop")
            trail_stop = state.get("trail_stop") if state.get("trailing_active") else None
            loss_stop = _entry_stop(u1)
            options = [("loss", loss_stop)]
            if trail_stop is not None:
                options.append(("trail", trail_stop))
            if lock_stop is not None:
                options.append(("profit", lock_stop))
            label, effective = min(options, key=lambda item: item[1])
            state["effective_label"] = label
            state["effective_stop"] = effective
            if close_p >= effective:
                if label == "profit":
                    return (
                        "SELLCLOSE",
                        f"StdDev Sell Profit Trail ({lock_gap:.2f}σ behind trough): {slope_seg} | Close (${close_p:,.2f}) >= Trail (${effective:,.2f})",
                    )
                if label == "trail":
                    return (
                        "SELLCLOSE",
                        f"StdDev Sell Trailing ({trail_mult:.2f}σ behind trough): {slope_seg} | Close (${close_p:,.2f}) >= Trail (${effective:,.2f})",
                    )
                return (
                    "SELLCLOSE",
                    f"StdDev Sell Loss{stop_seg}: {slope_seg} | Close (${close_p:,.2f}) >= Stop (${effective:,.2f})",
                )
            if _slope_decayed():
                return (
                    "SELLCLOSE",
                    f"StdDev Sell Slope Decay: entry {entry_deg_txt} -> now {deg_val:+.1f}° "
                    f"(>= {decay:.1f}° rise) | Close (${close_p:,.2f})",
                )
        return None, ""

    @staticmethod
    def _step_reversal_exit(
        side: str,
        row: pd.Series,
        prev_row: pd.Series,
        state: Dict[str, Any],
        stop_loss_sigma: float = 1.0,
        slope_decay_deg: float = 0.0,
        body_multiplier: float = 0.75,
        profit_arm_sigma: float = 1.2,
        profit_giveback_sigma: float = 0.25,
        exit_trend_gate: int = 0,
        min_degree: float = 45.0,
        vol_stop_distance: float = 0.0,
        intrabar_trail: bool = False,
    ) -> Tuple[Optional[str], str]:
        """Close on the separately-confirmed exit VWAP, profit guard, or hard stop.

        Exits use their own ``exit_vwap`` signal (a different window from the entry
        VWAP) confirmed on the next candle. The profit guard protects large winners
        by arming once price moves ``min(profit_arm_sigma, 1.0σ)`` in favour of the
        *entry* (or beyond ``vwap ± profit_arm_sigma``), then ratcheting a stop
        ``profit_giveback_sigma`` σ behind the peak, floored at the entry so an
        armed winner cannot turn into a loser. A wide catastrophe stop remains as
        a final safety net.

        ``exit_trend_gate`` keeps the fast VWAP exit from cutting a still-valid
        trend (the main source of early exits / lost profit capture):

        * 0 - off (legacy: always honour the exit-VWAP cross)
        * 1 - require the slope to flip against the position
        * 2 - require the slope angle to decay by ``slope_decay_deg`` from entry
        * 3 - require the slope angle to fall back below ``min_degree``
        * 4 - cut only losing trades on the VWAP cross; let winners ride the
              profit guard until the slope actually flips
        * 5 - VWAP exit disabled entirely; leave the trade to the stop loss and
              profit guard (used with a tight 1σ catastrophe stop)
        """
        close_p = float(row["close"])
        open_p = float(row["open"])
        high_p = float(row.get("high", close_p))
        low_p = float(row.get("low", close_p))
        vwap = float(row["vwap"]) if not pd.isna(row.get("vwap", np.nan)) else float(row["middle"])
        prev_close = float(prev_row["close"])
        prev_vwap = (
            float(prev_row["vwap"])
            if not pd.isna(prev_row.get("vwap", np.nan))
            else float(prev_row["middle"])
        )
        dev = float(row["deviation"])
        slope_lbl = str(row.get("slope", ""))
        deg_val = float(row.get("degree", 0.0))
        entry_p = state.get("entry_price")
        entry_dev = float(state.get("entry_dev") or dev or 0.0)
        entry_deg_raw = state.get("entry_degree")
        entry_deg = float(entry_deg_raw) if entry_deg_raw is not None else None
        _hs = state.get("hard_stop")
        _ht = state.get("hard_target")
        if side == "LONG":
            if _hs is not None and close_p <= float(_hs):
                state["exit_price"] = float(_hs)
                return ("BUYCLOSE", f"StdDev Long Hard SL @ ${float(_hs):,.2f} (close ${close_p:,.2f})")
            if _ht is not None and close_p >= float(_ht):
                state["exit_price"] = float(_ht)
                return ("BUYCLOSE", f"StdDev Long Target @ ${float(_ht):,.2f} (close ${close_p:,.2f})")
        else:
            if _hs is not None and close_p >= float(_hs):
                state["exit_price"] = float(_hs)
                return ("SELLCLOSE", f"StdDev Short Hard SL @ ${float(_hs):,.2f} (close ${close_p:,.2f})")
            if _ht is not None and close_p <= float(_ht):
                state["exit_price"] = float(_ht)
                return ("SELLCLOSE", f"StdDev Short Target @ ${float(_ht):,.2f} (close ${close_p:,.2f})")

        stop_size = float(stop_loss_sigma or 0.0)
        decay = float(slope_decay_deg or 0.0)
        arm = float(profit_arm_sigma or 0.0)
        giveback = float(profit_giveback_sigma or 0.0)
        entry_arm = min(arm, ENTRY_ARM_CAP_SIGMA) if arm > 0 else 0.0
        body = abs(close_p - open_p)
        body_avg = float(row.get("body_avg") or 0.0)
        strong = body_avg <= 0 or body >= body_avg * float(body_multiplier)
        is_green = close_p > open_p
        is_red = close_p < open_p
        slope_txt = f"slope={slope_lbl} ({deg_val:+.1f}°)"
        gate_mode = max(0, min(5, int(exit_trend_gate or 0)))

        def _trend_gate_ok() -> bool:
            """Return True when the trend has deteriorated enough to allow the VWAP exit."""
            if gate_mode == 0:
                return True
            if gate_mode == 5:
                return False
            flipped = (slope_lbl == "negative") if side == "LONG" else (slope_lbl == "positive")
            if gate_mode == 1:
                return flipped
            if gate_mode == 2:
                if entry_deg is None or decay <= 0:
                    return True
                decayed = (entry_deg - deg_val) >= decay if side == "LONG" else (deg_val - entry_deg) >= decay
                return decayed
            if gate_mode == 3:
                return deg_val < float(min_degree) if side == "LONG" else deg_val > -float(min_degree)
            # gate 4: only use the VWAP cross to cut trades that are not yet in profit.
            if entry_p is None:
                return True
            in_loss = close_p <= float(entry_p) if side == "LONG" else close_p >= float(entry_p)
            return in_loss or flipped

        # Catastrophe stop loss (safety net only; pivots no longer trigger exits).
        # Widen to the volatility budget so a normal day's noise cannot stop the
        # trade out prematurely.
        vol_stop = float(vol_stop_distance or 0.0)
        if entry_p is not None and stop_size > 0 and entry_dev > 0:
            stop_dist = max(stop_size * entry_dev, vol_stop)
            if side == "LONG":
                stop = float(entry_p) - stop_dist
                if close_p <= stop:
                    return (
                        "BUYCLOSE",
                        f"StdDev Long Catastrophe SL {stop_size:.2f}σ: {slope_txt} | Close (${close_p:,.2f}) <= Stop (${stop:,.2f})",
                    )
            else:
                stop = float(entry_p) + stop_dist
                if close_p >= stop:
                    return (
                        "SELLCLOSE",
                        f"StdDev Short Catastrophe SL {stop_size:.2f}σ: {slope_txt} | Close (${close_p:,.2f}) >= Stop (${stop:,.2f})",
                    )

        if entry_p is not None and dev > 0 and arm > 0 and giveback > 0:
            if side == "LONG":
                peak = max(float(state.get("peak_close", entry_p)), close_p)
                state["peak_close"] = peak
                gain_sigma = (peak - float(entry_p)) / entry_dev if entry_dev > 0 else 0.0
                arm_level = vwap + arm * dev
                # Arm once the trade has travelled the (capped) entry-relative arm
                # distance, OR once it closes beyond vwap + arm σ. The entry-relative
                # check is what actually protects winners: a trade entered far from
                # VWAP would otherwise need an extra arm*σ of travel before the guard
                # engaged, giving back the whole move. Requiring peak > entry still
                # prevents arming a trade that is not in profit.
                if ((high_p >= arm_level or close_p >= arm_level) or gain_sigma >= entry_arm) and peak > float(entry_p):
                    state["guard_armed"] = True
                if state.get("guard_armed"):
                    guard = peak - giveback * dev
                    # A profit guard must never lock in a loss: floor it at entry.
                    guard = max(guard, float(entry_p))
                    state["guard_stop"] = max(float(state.get("guard_stop", guard)), guard)
                guard = state.get("guard_stop")
                if guard is not None and close_p <= guard:
                    return (
                        "BUYCLOSE",
                        f"StdDev Long Profit Guard: {gain_sigma:.2f}σ peak ({peak:.2f}) → close (${close_p:,.2f}) <= guard (${guard:,.2f}) | {slope_txt}",
                    )
                if intrabar_trail and guard is not None and low_p <= guard:
                    # Intrabar trail hit: exit at the guard price, not the close.
                    state["exit_price"] = float(guard)
                    return (
                        "BUYCLOSE",
                        f"StdDev Long Profit Guard (intrabar): {gain_sigma:.2f}σ peak ({peak:.2f}) → low (${low_p:,.2f}) <= guard (${guard:,.2f}) | {slope_txt}",
                    )
            else:
                trough = min(float(state.get("peak_close", entry_p)), close_p)
                state["peak_close"] = trough
                gain_sigma = (float(entry_p) - trough) / entry_dev if entry_dev > 0 else 0.0
                arm_level = vwap - arm * dev
                # Mirror of the LONG arm rule: the capped entry-relative profit
                # arms the guard even when the entry sat far above VWAP.
                if ((low_p <= arm_level or close_p <= arm_level) or gain_sigma >= entry_arm) and trough < float(entry_p):
                    state["guard_armed"] = True
                if state.get("guard_armed"):
                    guard = trough + giveback * dev
                    # A profit guard must never lock in a loss: cap it at entry.
                    guard = min(guard, float(entry_p))
                    state["guard_stop"] = min(float(state.get("guard_stop", guard)), guard)
                guard = state.get("guard_stop")
                if guard is not None and close_p >= guard:
                    return (
                        "SELLCLOSE",
                        f"StdDev Short Profit Guard: {gain_sigma:.2f}σ peak ({trough:.2f}) → close (${close_p:,.2f}) >= guard (${guard:,.2f}) | {slope_txt}",
                    )
                if intrabar_trail and guard is not None and high_p >= guard:
                    # Intrabar trail hit: exit at the guard price, not the close.
                    state["exit_price"] = float(guard)
                    return (
                        "SELLCLOSE",
                        f"StdDev Short Profit Guard (intrabar): {gain_sigma:.2f}σ peak ({trough:.2f}) → high (${high_p:,.2f}) >= guard (${guard:,.2f}) | {slope_txt}",
                    )

        exit_vwap_raw = row.get("exit_vwap", np.nan)
        exit_vwap = float(exit_vwap_raw) if not pd.isna(exit_vwap_raw) else vwap
        flipped = (slope_lbl == "negative") if side == "LONG" else (slope_lbl == "positive")
        if side == "LONG":
            if bool(row.get("exit_long_signal")) and is_red and strong and _trend_gate_ok():
                return (
                    "BUYCLOSE",
                    f"StdDev Long Exit: strong red candle crossed below exit VWAP (${exit_vwap:,.2f}) at ${close_p:,.2f} | {slope_txt}",
                )
            if 1 <= gate_mode <= 4 and flipped and close_p < exit_vwap:
                return (
                    "BUYCLOSE",
                    f"StdDev Long Exit: slope flipped negative while Close (${close_p:,.2f}) < exit VWAP (${exit_vwap:,.2f}) | {slope_txt}",
                )
        else:
            if bool(row.get("exit_short_signal")) and is_green and strong and _trend_gate_ok():
                return (
                    "SELLCLOSE",
                    f"StdDev Short Exit: strong green candle crossed above exit VWAP (${exit_vwap:,.2f}) at ${close_p:,.2f} | {slope_txt}",
                )
            if 1 <= gate_mode <= 4 and flipped and close_p > exit_vwap:
                return (
                    "SELLCLOSE",
                    f"StdDev Short Exit: slope flipped positive while Close (${close_p:,.2f}) > exit VWAP (${exit_vwap:,.2f}) | {slope_txt}",
                )
        return None, ""

    @staticmethod
    def _flip_if_confirmed(exit_sig: Optional[str], exit_reason: str, row: pd.Series) -> Tuple[Optional[str], str]:
        """Flip to the opposite side only when that side's confirmed entry exists on the same candle."""
        try:
            buy_ok = not pd.isna(row.get("buy_signal", np.nan))
            sell_ok = not pd.isna(row.get("sell_signal", np.nan))
        except (TypeError, ValueError):
            buy_ok = sell_ok = False
        if exit_sig == "SELLCLOSE" and buy_ok:
            return "BUY", f"Short Exit -> LONG (confirmed VWAP entry) | {exit_reason}"
        if exit_sig == "BUYCLOSE" and sell_ok:
            return "SELL", f"Long Exit -> SHORT (confirmed VWAP entry) | {exit_reason}"
        return exit_sig, exit_reason

    @classmethod
    def evaluate_latest_signal(
        cls,
        df: pd.DataFrame,
        deviation_factor: float = 1.4,
        chunk_size: int = 500,
        rolling: bool = True,
        min_degree: float = 45.0,
        use_slope: bool = True,
        slope_lookback: int = 50,
        entry_vwap_window: Optional[int] = None,
        exit_vwap_window: int = 9,
        entry_confirm_bars: int = 1,
        exit_confirm_bars: int = 1,
        exit_body_multiplier: float = 0.75,
        profit_lock_sigma: float = 1.25,
        profit_lock_gap_sigma: float = 0.75,
        stop_loss_sigma: float = 1.0,
        trail_sigma: float = 1.0,
        slope_decay_deg: float = 20.0,
        slope_exit_mid_confirm: bool = True,
        profit_arm_sigma: float = 1.2,
        profit_giveback_sigma: float = 0.25,
        exit_trend_gate: int = 1,
        vol_stop_distance: float = 0.0,
        open_side: Optional[str] = None,
        open_notes: str = "",
        open_entry_time: Optional[Any] = None,
        open_entry_price: Optional[float] = None,
        open_stop_price: Optional[float] = None,
        open_target_price: Optional[float] = None,
        htf_vwap_timeframe: str = "1h",
        vwap_state_entry: bool = False,
        use_adx: bool = False,
        adx_threshold: float = 20.0,
        adx_period: int = 14,
        entry_buffer_sigma: float = 0.0,
        band_cross_sigma: float = 0.0,
        state_require_slope: bool = False,
        use_hard_target: bool = False,
        min_distance: float = 0.0,
    ) -> Dict[str, Any]:
        """Evaluate the latest fully closed candle (row -2) for StdDev Regression."""
        if len(df) < 20:
            return {"signal": "NONE", "reason": "Insufficient data"}
        df_calc = cls.prepare_dataframe(
            to_heikin_ashi(df),
            deviation_factor=deviation_factor,
            chunk_size=chunk_size,
            rolling=rolling,
            min_degree=min_degree,
            use_slope=use_slope,
            slope_lookback=slope_lookback,
            entry_vwap_window=entry_vwap_window,
            exit_vwap_window=exit_vwap_window,
            entry_confirm_bars=entry_confirm_bars,
            exit_confirm_bars=exit_confirm_bars,
            htf_vwap_timeframe=htf_vwap_timeframe,
            vwap_state_entry=vwap_state_entry,
            use_adx=use_adx,
            adx_threshold=adx_threshold,
            adx_period=adx_period,
            entry_buffer_sigma=entry_buffer_sigma,
            band_cross_sigma=band_cross_sigma,
            state_require_slope=state_require_slope,
        )
        # Heikin-Ashi is used only for indicators/signals. Execution, stops and
        # PnL must use the real traded OHLC, otherwise fills happen at synthetic
        # prices that do not exist on the exchange.
        if len(df_calc) == len(df):
            for _col in ("open", "high", "low", "close"):
                df_calc[_col] = df[_col].to_numpy(dtype=float)
        row = df_calc.iloc[-2]
        close_p = float(row["close"])
        mid_p = float(row["middle"])
        dev_p = float(row["deviation"])
        u1 = float(row["upper"])
        l1 = float(row["lower"])
        u2 = float(row["uppertwo"])
        l2 = float(row["lowertwo"])
        deg_val = float(row["degree"])
        slope_lbl = str(row["slope"])
        sigma_pos = ((close_p - mid_p) / dev_p) if dev_p > 0 else 0.0

        signal = "NONE"
        eval_ts = row.name
        eval_price = close_p
        is_intrabar_exit = False
        trailing_note = ""
        details: Dict[str, Any] = {}
        slope_txt = f"S{'+' if slope_lbl == 'positive' else '-'} {abs(deg_val):.1f}°"
        ladder_txt = cls._band_ladder_text(mid_p, u1, l1, u2, l2, close_p, sigma_pos)
        reason = (
            f"{slope_txt} | Wait (FLAT) | {ladder_txt} | "
            f"BUY on confirmed -2σ low pivot | "
            f"SELL on confirmed +2σ high pivot"
        )
        if open_side in ("LONG", "SHORT"):
            closed_df = df_calc.iloc[:-1]
            if open_entry_time is not None:
                after_entry = closed_df[closed_df.index > open_entry_time]
                eval_df = after_entry if len(after_entry) > 0 else closed_df.iloc[-1:]
            else:
                eval_df = closed_df.iloc[-1:]
            trail_state: Dict[str, Any] = {}
            prev_row = None
            if open_entry_price is not None:
                trail_state["entry_price"] = float(open_entry_price)
            if open_stop_price is not None:
                trail_state["hard_stop"] = float(open_stop_price)
            if open_target_price is not None:
                trail_state["hard_target"] = float(open_target_price)
            if open_entry_time is not None:
                try:
                    entry_pos = df_calc.index.get_loc(open_entry_time)
                    entry_row = df_calc.iloc[entry_pos]
                    trail_state["entry_dev"] = float(entry_row["deviation"])
                    trail_state["entry_degree"] = float(entry_row["degree"])
                    prev_row = entry_row
                except (IndexError, KeyError, TypeError, ValueError):
                    pass
            if "entry_dev" not in trail_state and len(eval_df) > 0:
                trail_state["entry_dev"] = float(eval_df.iloc[0]["deviation"])
            if prev_row is None and len(eval_df) > 0:
                prev_row = eval_df.iloc[0]
            for _, eval_row in eval_df.iterrows():
                exit_sig, exit_reason = cls._step_reversal_exit(
                    open_side,
                    eval_row,
                    prev_row,
                    trail_state,
                    stop_loss_sigma=stop_loss_sigma,
                    slope_decay_deg=slope_decay_deg,
                    body_multiplier=exit_body_multiplier,
                    profit_arm_sigma=profit_arm_sigma,
                    profit_giveback_sigma=profit_giveback_sigma,
                    exit_trend_gate=exit_trend_gate,
                    min_degree=min_degree,
                    vol_stop_distance=vol_stop_distance,
                )
                prev_row = eval_row
                if exit_sig is not None:
                    signal, reason = cls._flip_if_confirmed(exit_sig, exit_reason, eval_row)
                    if signal in ("BUYCLOSE", "SELLCLOSE"):
                        eval_ts = eval_row.name
                        if trail_state.get("exit_price") is not None:
                            eval_price = float(trail_state["exit_price"])
                            is_intrabar_exit = True
                        else:
                            eval_price = float(eval_row["close"])
                    break
            # Exits are evaluated only on closed candles. Evaluating the forming
            # candle produced wick-driven "intrabar" closes that were net negative
            # (avg -0.24/trade vs +1.14 for closed-candle exits) and diverged from
            # the backtest. Keep buyclose/sellclose on closed bars only.
            if signal == "NONE":
                ep = float(open_entry_price) if open_entry_price is not None else None
                pnl_txt = ""
                if ep and ep > 0:
                    pnl_pct = ((close_p - ep) / ep * 100.0) if open_side == "LONG" else ((ep - close_p) / ep * 100.0)
                    pnl_txt = f" | {pnl_pct:+.2f}% from entry"
                eff_stop = None
                if ep is not None and stop_loss_sigma and stop_loss_sigma > 0 and dev_p > 0:
                    eff_stop = ep - stop_loss_sigma * dev_p if open_side == "LONG" else ep + stop_loss_sigma * dev_p
                vwap_now = float(row["vwap"]) if not pd.isna(row.get("vwap", np.nan)) else mid_p
                exit_vwap_now = float(row["exit_vwap"]) if not pd.isna(row.get("exit_vwap", np.nan)) else vwap_now

                gate_mode = max(0, min(5, int(exit_trend_gate or 0)))
                checks = []

                def _add_check(label: str, passed: bool, detail: str) -> None:
                    checks.append({"label": label, "status": "PASS" if passed else "FAIL", "detail": detail})

                _hs = trail_state.get("hard_stop")
                _ht = trail_state.get("hard_target")
                if _ht is not None:
                    hit = close_p >= float(_ht) if open_side == "LONG" else close_p <= float(_ht)
                    _add_check("Hard TP", hit, f"${float(_ht):,.2f} · dist ${abs(close_p - float(_ht)):,.2f}")
                if _hs is not None:
                    hit = close_p <= float(_hs) if open_side == "LONG" else close_p >= float(_hs)
                    _add_check("Hard SL", hit, f"${float(_hs):,.2f} · dist ${abs(close_p - float(_hs)):,.2f}")
                guard = trail_state.get("guard_stop")
                if guard is not None:
                    hit = close_p <= float(guard) if open_side == "LONG" else close_p >= float(guard)
                    _add_check("Profit guard", hit, f"${float(guard):,.2f}")

                is_red = close_p < float(row["open"])
                is_green = close_p > float(row["open"])
                body = abs(close_p - float(row["open"]))
                body_avg = float(row.get("body_avg") or 0.0)
                strong = body_avg <= 0 or body >= body_avg * float(exit_body_multiplier or 0.0)
                if open_side == "LONG":
                    vwap_cross = bool(row.get("exit_long_signal")) and is_red and strong
                else:
                    vwap_cross = bool(row.get("exit_short_signal")) and is_green and strong
                if gate_mode != 5:
                    _add_check("Exit VWAP cross", vwap_cross, f"close ${close_p:,.2f} vs exit VWAP ${exit_vwap_now:,.2f}")

                flipped = (slope_lbl == "negative") if open_side == "LONG" else (slope_lbl == "positive")
                if gate_mode == 0:
                    gate_ok, gate_txt = True, "off"
                elif gate_mode == 5:
                    gate_ok, gate_txt = False, "VWAP exit disabled"
                elif gate_mode == 1:
                    gate_ok, gate_txt = flipped, "slope flip"
                elif gate_mode == 2:
                    entry_deg = trail_state.get("entry_degree")
                    decay = float(slope_decay_deg or 0.0)
                    if entry_deg is None or decay <= 0:
                        gate_ok = True
                    else:
                        gate_ok = ((float(entry_deg) - deg_val) >= decay) if open_side == "LONG" else ((deg_val - float(entry_deg)) >= decay)
                    gate_txt = f"slope decay {decay:.1f}°"
                elif gate_mode == 3:
                    gate_ok = (deg_val < float(min_degree)) if open_side == "LONG" else (deg_val > -float(min_degree))
                    gate_txt = f"angle below {float(min_degree):.1f}°"
                else:
                    in_loss = (close_p <= ep) if (ep is not None and open_side == "LONG") else ((close_p >= ep) if ep is not None else False)
                    gate_ok = in_loss or flipped
                    gate_txt = "loser or slope flip"
                _add_check(f"Slope gate {gate_mode}", gate_ok, f"{gate_txt} · {slope_txt}")

                passed_count = sum(1 for c in checks if c["status"] == "PASS")
                gate_desc = {
                    0: "exit VWAP cross",
                    1: "slope flip + VWAP cross",
                    2: "slope decay + VWAP cross",
                    3: "slope below min angle + VWAP cross",
                    4: "VWAP cross if losing / slope flip if winning",
                    5: "stop / profit guard only (VWAP exit off)",
                }[gate_mode]
                waiting = f"hard TP/SL or {gate_desc}"
                if guard is not None:
                    waiting = f"profit guard, {waiting}"
                summary = f"HOLD {open_side}{pnl_txt} · {passed_count}/{len(checks)} exit checks met · waiting: {waiting}"
                detail_lines = [f"{c['status']} {c['label']}: {c['detail']}" for c in checks]
                reason = summary + "\n" + "\n".join(detail_lines)
                trailing_note = f"Trail: waiting for {waiting}"
                details = {
                    "summary": summary,
                    "exit_waiting": waiting,
                    "condition_checks": checks,
                }
        else:
            if not pd.isna(row["buy_signal"]):
                signal = "BUY"
                entry_dev = float(row["deviation"])
                stop_txt = f"SL {stop_loss_sigma:.2f}σ (${close_p - stop_loss_sigma * entry_dev:,.2f})" if stop_loss_sigma and stop_loss_sigma > 0 else f"SL -1σ (${l1:,.2f})"
                reason = f"{slope_txt} | BUY (VWAP Cross) | {ladder_txt} | {stop_txt}"
            elif not pd.isna(row["sell_signal"]):
                signal = "SELL"
                entry_dev = float(row["deviation"])
                stop_txt = f"SL {stop_loss_sigma:.2f}σ (${close_p + stop_loss_sigma * entry_dev:,.2f})" if stop_loss_sigma and stop_loss_sigma > 0 else f"SL +1σ (${u1:,.2f})"
                reason = f"{slope_txt} | SELL (VWAP Cross) | {ladder_txt} | {stop_txt}"

        target_distance = None
        hard_stop_dist = None
        if signal in ("BUY", "SELL"):
            if use_hard_target:
                # Optional zone-aware target. Disabled by default: the fixed TP
                # cut winners short, so the profit guard / VWAP exit manages the
                # trade instead.
                try:
                    midf = float(row["middle"])
                    devf = float(row["deviation"])
                    if devf > 0:
                        dist_sigma = abs(float(eval_price) - midf) / devf
                        zone = int(max(0.0, dist_sigma))
                        n_sigma = zone + 2
                        band = (midf + n_sigma * devf) if signal == "BUY" else (midf - n_sigma * devf)
                        target_distance = abs(band - float(eval_price))
                except (TypeError, ValueError, KeyError):
                    target_distance = None
                if min_distance and float(min_distance) > 0:
                    target_distance = max(target_distance or 0.0, float(min_distance))

            entry_dev = float(row["deviation"])
            sigma_stop = float(stop_loss_sigma) * entry_dev if (stop_loss_sigma and float(stop_loss_sigma) > 0) else 0.0
            # The hard stop is the wider of the strategy's sigma stop and the
            # volatility floor. Using the floor alone made live stops ~4x tighter
            # than the backtest and what the signal plan displayed.
            hard_stop_dist = max(sigma_stop, float(vol_stop_distance or 0.0))
            stop_px = close_p - hard_stop_dist if signal == "BUY" else close_p + hard_stop_dist
            target_px = (close_p + (target_distance or 0.0)) if signal == "BUY" else (close_p - (target_distance or 0.0))
            plan_bits = []
            if target_distance and float(target_distance) > 0:
                plan_bits.append(f"TP ${target_px:,.2f}")
            if hard_stop_dist > 0:
                plan_bits.append(f"SL ${stop_px:,.2f}")
            plan = " / ".join(plan_bits) if plan_bits else "exit VWAP cross"
            exit_plan = f"waiting for {plan}"
            if profit_arm_sigma and float(profit_arm_sigma) > 0:
                exit_plan += " · profit guard after arm"
            reason = f"{reason} | Exit plan: {exit_plan}"
            details = {"summary": f"{signal} · {exit_plan}", "exit_plan": exit_plan}

        return {
            "signal": signal,
            "reason": reason,
            "timestamp": eval_ts,
            "price": eval_price,
            "fast_ema": float(row["middle"]),
            "slow_ema": u1,
            "active_price": float(df_calc.iloc[-1]["close"]),
            "slope": str(row["slope"]),
            "degree": round(float(row["degree"]), 1),
            "is_intrabar_exit": is_intrabar_exit,
            "trailing_note": trailing_note,
            "stop_distance": hard_stop_dist if signal in ("BUY", "SELL") else None,
            "target_distance": target_distance,
            "details": details,
        }

    @classmethod
    def run_backtest(
        cls,
        df: pd.DataFrame,
        symbol: str = "BTCUSDT",
        deviation_factor: float = 1.4,
        chunk_size: int = 500,
        rolling: bool = True,
        min_degree: float = 45.0,
        use_slope: bool = True,
        slope_lookback: int = 50,
        entry_vwap_window: Optional[int] = None,
        exit_vwap_window: int = 9,
        entry_confirm_bars: int = 1,
        exit_confirm_bars: int = 1,
        exit_body_multiplier: float = 0.75,
        profit_lock_sigma: float = 1.25,
        profit_lock_gap_sigma: float = 0.75,
        stop_loss_sigma: float = 1.0,
        trail_sigma: float = 1.0,
        slope_decay_deg: float = 20.0,
        slope_exit_mid_confirm: bool = True,
        profit_arm_sigma: float = 1.2,
        profit_giveback_sigma: float = 0.25,
        exit_trend_gate: int = 1,
        vol_stop_distance: float = 0.0,
        qty: float = 1.0,
        fee_pct: float = 0.0005,
        chart_tail_n: int = 240,
        htf_bias: Optional[pd.Series] = None,
        htf_vwap_timeframe: str = "1h",
        vwap_state_entry: bool = False,
        use_adx: bool = False,
        adx_threshold: float = 20.0,
        adx_period: int = 14,
        entry_buffer_sigma: float = 0.0,
        band_cross_sigma: float = 0.0,
        state_require_slope: bool = False,
        use_hard_target: bool = False,
        min_distance: float = 0.0,
    ) -> Dict[str, Any]:
        """Run a backtest of the StandardDeviation regression channel strategy.

        ``htf_bias`` optionally gates entries by a higher-timeframe trend aligned
        to the candle index: 1 = only LONG entries, -1 = only SHORT entries,
        0/NaN = no restriction.
        """
        if len(df) < 20:
            raise ValueError("Need at least 20 candles to run StandardDeviation backtest.")
        if min_distance and float(min_distance) > 0:
            vol_stop_distance = max(float(vol_stop_distance or 0.0), float(min_distance))

        df_calc = cls.prepare_dataframe(
            to_heikin_ashi(df),
            deviation_factor=deviation_factor,
            chunk_size=chunk_size,
            rolling=rolling,
            min_degree=min_degree,
            use_slope=use_slope,
            slope_lookback=slope_lookback,
            entry_vwap_window=entry_vwap_window,
            exit_vwap_window=exit_vwap_window,
            entry_confirm_bars=entry_confirm_bars,
            exit_confirm_bars=exit_confirm_bars,
            htf_vwap_timeframe=htf_vwap_timeframe,
            vwap_state_entry=vwap_state_entry,
            use_adx=use_adx,
            adx_threshold=adx_threshold,
            adx_period=adx_period,
            entry_buffer_sigma=entry_buffer_sigma,
            band_cross_sigma=band_cross_sigma,
            state_require_slope=state_require_slope,
        )
        # Keep Heikin-Ashi OHLC for chart display, then use raw OHLC for
        # execution, stops and PnL.
        ha_ohlc = df_calc[["open", "high", "low", "close"]].copy()
        if len(df_calc) == len(df):
            for _col in ("open", "high", "low", "close"):
                df_calc[_col] = df[_col].to_numpy(dtype=float)

        open_pos: Optional[Dict[str, Any]] = None
        trades: List[Dict[str, Any]] = []
        signals: List[Dict[str, Any]] = []
        cum_pnl = 0.0
        peak_pnl = 0.0
        max_dd = 0.0
        peak_time: Optional[str] = None
        max_dd_start: Optional[str] = None
        max_dd_end: Optional[str] = None
        trade_seq = 0

        for i in range(1, len(df_calc)):
            row = df_calc.iloc[i]
            close_p = float(row["close"])
            ts = row.name

            bias = 0
            if htf_bias is not None:
                try:
                    bias_raw = htf_bias.get(ts)
                    if bias_raw is not None and np.isfinite(bias_raw):
                        bias = int(bias_raw)
                except (TypeError, ValueError):
                    bias = 0
            long_ok = bias >= 0
            short_ok = bias <= 0

            calc_dev = float(row["deviation"])
            calc_mid = float(row["middle"])
            calc_stop_dist = max(float(stop_loss_sigma or 0) * calc_dev, float(min_distance or 0))
            calc_target_dist = 0.0
            if use_hard_target and calc_dev > 0:
                zone = int(max(0.0, abs(close_p - calc_mid) / calc_dev))
                band = (
                    calc_mid + (zone + 2) * calc_dev
                    if close_p >= calc_mid
                    else calc_mid - (zone + 2) * calc_dev
                )
                calc_target_dist = abs(band - close_p)

            if open_pos is None:
                if not pd.isna(row["buy_signal"]) and long_ok:
                    trade_seq += 1
                    deg_val = float(row["degree"])
                    entry_dev = float(row["deviation"])
                    stop_txt = f"SL {stop_loss_sigma:.2f}σ (${close_p - stop_loss_sigma * entry_dev:,.2f})" if stop_loss_sigma and stop_loss_sigma > 0 else f"SL -1σ (${float(row['lower']):,.2f})"
                    reason = (
                        f"StdDev BUY (VWAP Cross): slope={row['slope']} (deg={deg_val:+.1f}°) | "
                        f"Close (${close_p:,.2f}) > VWAP (${float(row['vwap']):,.2f}) | {stop_txt}"
                    )
                    open_pos = {
                        "id": trade_seq,
                        "symbol": symbol,
                        "side": "LONG",
                        "trail_state": {
                            "entry_price": close_p,
                            "entry_dev": entry_dev,
                            "entry_degree": float(row["degree"]),
                            "hard_stop": close_p - calc_stop_dist,
                            **({"hard_target": close_p + calc_target_dist} if calc_target_dist > 0 else {}),
                        },
                        "entry_time": ts.isoformat(),
                        "entry_price": close_p,
                        "quantity": qty,
                        "cost": qty * close_p,
                        "entry_fee": qty * close_p * fee_pct,
                        "stop_price": round(close_p - calc_stop_dist, 6),
                        "target_price": round(close_p + calc_target_dist, 6) if calc_target_dist > 0 else None,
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
                        "slope": str(row["slope"]),
                        "degree": round(deg_val, 1),
                    })
                elif not pd.isna(row["sell_signal"]) and short_ok:
                    trade_seq += 1
                    deg_val = float(row["degree"])
                    entry_dev = float(row["deviation"])
                    stop_txt = f"SL {stop_loss_sigma:.2f}σ (${close_p + stop_loss_sigma * entry_dev:,.2f})" if stop_loss_sigma and stop_loss_sigma > 0 else f"SL +1σ (${float(row['upper']):,.2f})"
                    reason = (
                        f"StdDev SELL (VWAP Cross): slope={row['slope']} (deg={deg_val:+.1f}°) | "
                        f"Close (${close_p:,.2f}) < VWAP (${float(row['vwap']):,.2f}) | {stop_txt}"
                    )
                    open_pos = {
                        "id": trade_seq,
                        "symbol": symbol,
                        "side": "SHORT",
                        "trail_state": {
                            "entry_price": close_p,
                            "entry_dev": entry_dev,
                            "entry_degree": float(row["degree"]),
                            "hard_stop": close_p + calc_stop_dist,
                            **({"hard_target": close_p - calc_target_dist} if calc_target_dist > 0 else {}),
                        },
                        "entry_time": ts.isoformat(),
                        "entry_price": close_p,
                        "quantity": qty,
                        "cost": qty * close_p,
                        "entry_fee": qty * close_p * fee_pct,
                        "stop_price": round(close_p + calc_stop_dist, 6),
                        "target_price": round(close_p - calc_target_dist, 6) if calc_target_dist > 0 else None,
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
                        "slope": str(row["slope"]),
                        "degree": round(deg_val, 1),
                    })
            else:
                exit_sig, exit_reason = cls._step_reversal_exit(
                    open_pos["side"],
                    row,
                    df_calc.iloc[i - 1],
                    open_pos["trail_state"],
                    stop_loss_sigma=stop_loss_sigma,
                    slope_decay_deg=slope_decay_deg,
                    body_multiplier=exit_body_multiplier,
                    profit_arm_sigma=profit_arm_sigma,
                    profit_giveback_sigma=profit_giveback_sigma,
                    exit_trend_gate=exit_trend_gate,
                    min_degree=min_degree,
                    vol_stop_distance=vol_stop_distance,
                )

                if exit_sig is not None:
                    exit_p = float(open_pos["trail_state"].get("exit_price") or close_p)
                    exit_fee = qty * exit_p * fee_pct
                    gross = (
                        (exit_p - open_pos["entry_price"]) * qty
                        if open_pos["side"] == "LONG"
                        else (open_pos["entry_price"] - exit_p) * qty
                    )
                    net_pnl = gross - open_pos["entry_fee"] - exit_fee
                    pnl_pct = (net_pnl / open_pos["cost"] * 100.0) if open_pos["cost"] else 0.0
                    cum_pnl += net_pnl
                    if cum_pnl > peak_pnl:
                        peak_pnl = cum_pnl
                        peak_time = ts.isoformat()
                    dd = peak_pnl - cum_pnl
                    if dd > max_dd:
                        max_dd = dd
                        max_dd_start = peak_time or open_pos["entry_time"]
                        max_dd_end = ts.isoformat()
                    outcome_tag = "WIN" if net_pnl > 0 else "LOSS"
                    tagged_exit = f"[{outcome_tag} | ${net_pnl:+,.2f}] {exit_reason}"
                    trades.append({
                        "id": open_pos["id"],
                        "account_name": "Backtest",
                        "symbol": symbol,
                        "status": "CLOSED",
                        "side": open_pos["side"],
                        "entry_price": open_pos["entry_price"],
                        "exit_price": exit_p,
                        "stop_price": open_pos.get("stop_price"),
                        "target_price": open_pos.get("target_price"),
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
                        "price": exit_p,
                        "executed": True,
                        "message": tagged_exit,
                        "slope": str(row["slope"]),
                        "degree": round(float(row["degree"]), 1),
                    })
                    # Close flat on exit so next entry respects min_degree and entry_kind
                    open_pos = None
                    flip_sig = None
                    flip_reason = ""
                    if exit_sig == "SELLCLOSE" and not pd.isna(row["buy_signal"]) and long_ok:
                        flip_sig = "BUY"
                        flip_reason = f"Short Exit -> LONG (confirmed VWAP entry) | {exit_reason}"
                    elif exit_sig == "BUYCLOSE" and not pd.isna(row["sell_signal"]) and short_ok:
                        flip_sig = "SELL"
                        flip_reason = f"Long Exit -> SHORT (confirmed VWAP entry) | {exit_reason}"
                    if flip_sig in ("BUY", "SELL"):
                        trade_seq += 1
                        new_side = "LONG" if flip_sig == "BUY" else "SHORT"
                        entry_cost = qty * close_p
                        flip_note = f"StdDev FLIP {new_side} (VWAP reversal): {flip_reason}"
                        open_pos = {
                            "id": trade_seq,
                            "symbol": symbol,
                            "side": new_side,
                            "trail_state": {
                                "entry_price": close_p,
                                "entry_dev": float(row["deviation"]),
                                "entry_degree": float(row["degree"]),
                                "hard_stop": close_p - calc_stop_dist if new_side == "LONG" else close_p + calc_stop_dist,
                                **({"hard_target": close_p + calc_target_dist if new_side == "LONG" else close_p - calc_target_dist} if calc_target_dist > 0 else {}),
                            },
                            "entry_time": ts.isoformat(),
                            "entry_price": close_p,
                            "quantity": qty,
                            "cost": entry_cost,
                            "entry_fee": entry_cost * fee_pct,
                            "stop_price": round(close_p - calc_stop_dist if new_side == "LONG" else close_p + calc_stop_dist, 6),
                            "target_price": round(close_p + calc_target_dist if new_side == "LONG" else close_p - calc_target_dist, 6) if calc_target_dist > 0 else None,
                            "notes": flip_note,
                        }
                        signals.append({
                            "account_name": "Backtest",
                            "timestamp": ts.isoformat(),
                            "symbol": symbol,
                            "signal": flip_sig,
                            "price": close_p,
                            "executed": True,
                            "message": flip_note,
                            "slope": str(row["slope"]),
                            "degree": round(float(row["degree"]), 1),
                        })

        if open_pos is not None:
            trades.append({
                "id": open_pos["id"],
                "account_name": "Backtest",
                "symbol": symbol,
                "status": "OPEN",
                "side": open_pos["side"],
                "entry_price": open_pos["entry_price"],
                "exit_price": None,
                "stop_price": open_pos.get("stop_price"),
                "target_price": open_pos.get("target_price"),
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

        chart_df = df_calc.tail(chart_tail_n).copy()
        if len(ha_ohlc) == len(df_calc):
            ha_tail = ha_ohlc.tail(chart_tail_n)
            for _col in ("open", "high", "low", "close"):
                chart_df[_col] = ha_tail[_col]
        raw_tail = df_calc.tail(chart_tail_n)
        from trading.services.pivots import find_stddev_pivots

        pivot_rows = find_stddev_pivots(chart_df, left=3, right=3, require_reversal=True, sigma=1.0)
        chart_pivots = [
            {
                "time": int(chart_df.index[p["index"]].timestamp()),
                "timestamp": chart_df.index[p["index"]].isoformat(),
                "price": round(float(p["price"]), 6),
                "kind": p["kind"],
                "band": p.get("band", "1σ"),
            }
            for p in pivot_rows
        ]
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
                "max_drawdown_start": max_dd_start,
                "max_drawdown_end": max_dd_end,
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
                "raw_open": [float(v) for v in raw_tail["open"]],
                "raw_high": [float(v) for v in raw_tail["high"]],
                "raw_low": [float(v) for v in raw_tail["low"]],
                "raw_close": [float(v) for v in raw_tail["close"]],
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
                    "exit_vwap": [float(v) for v in chart_df["exit_vwap"]],
                    "vwap_1h": [float(v) for v in chart_df["vwap_1h"]] if "vwap_1h" in chart_df.columns else [float(v) for v in chart_df["vwap"]],
                    "slope": str(chart_df["slope"].iloc[-1]) if len(chart_df) > 0 else "positive",
                    "degree": round(float(chart_df["degree"].iloc[-1]), 1) if len(chart_df) > 0 else 0.0,
                },
                "stddev_diff": [float(c - m) for c, m in zip(chart_df["close"], chart_df["middle"])],
                "slope_series": [str(v) for v in chart_df["slope"]],
                "degree_series": [round(float(v), 2) for v in chart_df["degree"]],
                "pivots": chart_pivots,
                "trade_markers": [
                    {
                        "id": tr["id"],
                        "side": tr["side"],
                        "entry_time": tr["entry_time"],
                        "entry_price": tr["entry_price"],
                        "exit_time": tr["exit_time"],
                        "exit_price": tr["exit_price"],
                        "stop_price": tr.get("stop_price"),
                        "target_price": tr.get("target_price"),
                    }
                    for tr in trades
                ],
            },
            "recent_trades": list(reversed(trades)),
            "recent_signals": list(reversed(signals)),
        }
