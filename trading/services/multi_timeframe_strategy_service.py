"""Multi-strategy engine implementing the strategy_name.md research ideas.

Sub-strategies (all on completed bars):
  A trend continuation (EMA 9/21/50 + ADX + RSI + 15m EMA context)
  B Bollinger mean reversion
  C volatility squeeze breakout (BB inside Keltner + Donchian break)
  D VWAP deviation reversion
  E MACD momentum acceleration
  F Donchian breakout with ATR expansion
  G Stochastic-RSI exhaustion reversal

`mtf_mode` selects a single idea or `auto` (regime router):
  - squeeze recently -> C / F (breakout)
  - ADX high (trend)  -> A / E
  - ADX low  (range)  -> B / D / G (reversion)

Risk: 1.5xATR initial stop, 2xATR trailing from best, opposite-signal / EMA
cross / max-hold exits. Completed bars only; no look-ahead.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

DEFAULTS: Dict[str, Any] = {
    "mtf_mode": "auto",
    "ema_fast": 9, "ema_medium": 21, "ema_slow": 50,
    "adx_period": 14, "adx_trend": 20.0, "adx_range": 20.0, "adx_min": 20.0,
    "adx_max_entry": 32.0, "adx_min_entry": 20.0,
    "pullback_atr": 1.0, "max_chase_atr": 2.0,
    "rsi_period": 14, "rsi7_period": 7,
    "rsi_long_low": 52.0, "rsi_long_high": 68.0, "rsi_short_low": 32.0, "rsi_short_high": 48.0,
    "rsi7_long": 30.0, "rsi7_short": 70.0,
    "atr_period": 14, "sl_atr_mult": 3.0, "trail_atr_mult": 5.0, "max_hold_bars": 24,
    "trail_arm_r": 1.0, "breakeven_r": 1.0, "use_ema_exit": False,
    "htf_timeframe": "1d", "htf_ema_fast": 20, "htf_ema_slow": 50,
    "tp_r": 3.0, "use_htf_filter": True,
    "bb_len": 20, "bb_std": 2.0, "kc_mult": 1.5, "donchian_len": 20,
    "squeeze_bars": 3, "squeeze_lookback": 10,
    "vwap_window": 20, "vwap_dev": 2.0,
    "roc_window": 5, "roc_threshold": 0.1,
    "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
    "stoch_rsi_len": 14, "stoch_k": 3, "stoch_d": 3,
}


def _ema(s, n):
    return s.ewm(span=max(1, int(n)), adjust=False).mean()


def _rsi(close, period):
    d = close.diff()
    g = d.clip(lower=0.0); l = (-d).clip(lower=0.0)
    a = 1.0 / max(2, int(period))
    ag = g.ewm(alpha=a, adjust=False, min_periods=period).mean()
    al = l.ewm(alpha=a, adjust=False, min_periods=period).mean()
    rs = ag / al.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50.0)


def _atr(df, period):
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([(h - l).abs(), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / max(2, int(period)), adjust=False, min_periods=period).mean()


def _adx(df, period):
    p = max(2, int(period))
    h, l, c = df["high"], df["low"], df["close"]
    up = h.diff(); dn = -l.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = pd.concat([(h - l).abs(), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    a = 1.0 / p
    atr = tr.ewm(alpha=a, adjust=False, min_periods=p).mean()
    pdi = 100 * pd.Series(pdm, index=df.index).ewm(alpha=a, adjust=False, min_periods=p).mean() / atr
    mdi = 100 * pd.Series(mdm, index=df.index).ewm(alpha=a, adjust=False, min_periods=p).mean() / atr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=a, adjust=False, min_periods=p).mean().fillna(0.0)


def _stoch_rsi(close, rsi_period, stoch_len, k, d):
    r = _rsi(close, rsi_period)
    lo = r.rolling(int(stoch_len)).min()
    hi = r.rolling(int(stoch_len)).max()
    st = 100 * (r - lo) / (hi - lo).replace(0, np.nan)
    kk = st.rolling(int(k)).mean()
    dd = kk.rolling(int(d)).mean()
    return kk, dd


class MultiTimeframeStrategyService:
    DEFAULT_PARAMS = DEFAULTS

    @classmethod
    def _prepare(cls, df: pd.DataFrame, params: Dict[str, Any]) -> pd.DataFrame:
        p = {**DEFAULTS, **(params or {})}
        o = df.copy()
        c = o["close"]
        o["ema_fast"] = _ema(c, p["ema_fast"])
        o["ema_medium"] = _ema(c, p["ema_medium"])
        o["ema_slow"] = _ema(c, p["ema_slow"])
        o["ema20"] = _ema(c, 20)
        o["adx"] = _adx(o, p["adx_period"])
        o["rsi"] = _rsi(c, p["rsi_period"])
        o["rsi7"] = _rsi(c, p["rsi7_period"])
        o["atr"] = _atr(o, p["atr_period"])

        # Bollinger
        bb_mid = c.rolling(int(p["bb_len"])).mean()
        bb_std = c.rolling(int(p["bb_len"])).std(ddof=0)
        o["bb_mid"] = bb_mid
        o["bb_up"] = bb_mid + float(p["bb_std"]) * bb_std
        o["bb_dn"] = bb_mid - float(p["bb_std"]) * bb_std
        # Keltner
        kc_mid = _ema(c, 20)
        o["kc_up"] = kc_mid + float(p["kc_mult"]) * o["atr"]
        o["kc_dn"] = kc_mid - float(p["kc_mult"]) * o["atr"]
        # Donchian (prior N bars, excludes current)
        N = int(p["donchian_len"])
        o["don_hi"] = o["high"].rolling(N).max().shift(1)
        o["don_lo"] = o["low"].rolling(N).min().shift(1)
        # MACD
        macd = _ema(c, p["macd_fast"]) - _ema(c, p["macd_slow"])
        sig = _ema(macd, p["macd_signal"])
        o["macd_hist"] = macd - sig
        # ROC
        o["roc"] = c.pct_change(int(p["roc_window"])) * 100.0
        # Stoch RSI
        kk, dd = _stoch_rsi(c, p["rsi_period"], p["stoch_rsi_len"], p["stoch_k"], p["stoch_d"])
        o["stoch_k"] = kk
        o["stoch_d"] = dd
        # Rolling VWAP
        typ = (o["high"] + o["low"] + o["close"] + o["open"]) / 4.0
        vol = o["volume"].rolling(int(p["vwap_window"]), min_periods=1).sum()
        pv = (typ * o["volume"]).rolling(int(p["vwap_window"]), min_periods=1).sum()
        o["vwap"] = np.where(vol > 0, pv / vol, c)
        vwap_dev = c.rolling(int(p["bb_len"])).std(ddof=0)
        o["vwap_up2"] = o["vwap"] + float(p["vwap_dev"]) * vwap_dev
        o["vwap_dn2"] = o["vwap"] - float(p["vwap_dev"]) * vwap_dev

        # HTF EMA context
        if isinstance(o.index, pd.DatetimeIndex):
            try:
                htf = c.resample(str(p["htf_timeframe"])).last().dropna()
                hf = _ema(htf, p["htf_ema_fast"]); hs = _ema(htf, p["htf_ema_slow"])
                o["htf_fast"] = hf.reindex(o.index, method="ffill")
                o["htf_slow"] = hs.reindex(o.index, method="ffill")
            except Exception:
                o["htf_fast"] = o["ema_medium"]; o["htf_slow"] = o["ema_slow"]
        else:
            o["htf_fast"] = o["ema_medium"]; o["htf_slow"] = o["ema_slow"]

        up = o["close"] > o["open"]; dn = o["close"] < o["open"]
        above_htf = o["htf_fast"] > o["htf_slow"]; below_htf = o["htf_fast"] < o["htf_slow"]

        # Squeeze state
        squeeze = (o["bb_up"] < o["kc_up"]) & (o["bb_dn"] > o["kc_dn"])
        o["squeeze_recent"] = squeeze.astype(int).rolling(int(p["squeeze_lookback"]), min_periods=1).max() > 0
        o["in_squeeze"] = squeeze.astype(int).rolling(int(p["squeeze_bars"]), min_periods=1).sum() >= int(p["squeeze_bars"])
        adx_rising = o["adx"] > o["adx"].shift(1)
        macd_rising = o["macd_hist"] > o["macd_hist"].shift(1)
        macd_rising2 = macd_rising & (o["macd_hist"].shift(1) > o["macd_hist"].shift(2))

        # A: trend continuation
        A_long = ((o["ema_fast"] > o["ema_medium"]) & (o["ema_medium"] > o["ema_slow"])
                  & (o["adx"] > float(p["adx_trend"]))
                  & (o["rsi"] >= float(p["rsi_long_low"])) & (o["rsi"] <= float(p["rsi_long_high"]))
                  & above_htf & (o["close"] > o["ema_medium"]))
        A_short = ((o["ema_fast"] < o["ema_medium"]) & (o["ema_medium"] < o["ema_slow"])
                   & (o["adx"] > float(p["adx_trend"]))
                   & (o["rsi"] >= float(p["rsi_short_low"])) & (o["rsi"] <= float(p["rsi_short_high"]))
                   & below_htf & (o["close"] < o["ema_medium"]))
        # B: Bollinger reversion
        B_long = ((o["close"].shift(1) < o["bb_dn"].shift(1)) & (o["close"] > o["bb_dn"])
                  & (o["rsi7"] < float(p["rsi7_long"])) & (o["adx"] < float(p["adx_range"])) & up)
        B_short = ((o["close"].shift(1) > o["bb_up"].shift(1)) & (o["close"] < o["bb_up"])
                   & (o["rsi7"] > float(p["rsi7_short"])) & (o["adx"] < float(p["adx_range"])) & dn)
        # C: squeeze breakout + Donchian
        C_long = o["squeeze_recent"] & (o["close"] > o["don_hi"]) & adx_rising & up
        C_short = o["squeeze_recent"] & (o["close"] < o["don_lo"]) & adx_rising & dn
        # D: VWAP reversion
        D_long = ((o["close"].shift(1) < o["vwap_dn2"].shift(1)) & (o["close"] > o["vwap_dn2"])
                  & (o["rsi"] < 30) & (o["adx"] < float(p["adx_range"])) & up)
        D_short = ((o["close"].shift(1) > o["vwap_up2"].shift(1)) & (o["close"] < o["vwap_up2"])
                   & (o["rsi"] > 70) & (o["adx"] < float(p["adx_range"])) & dn)
        # E: momentum acceleration
        E_long = ((o["macd_hist"] > 0) & macd_rising2 & (o["roc"] > float(p["roc_threshold"]))
                  & (o["rsi"] >= 55) & (o["rsi"] <= 75) & adx_rising & (o["adx"] > float(p["adx_min"]))
                  & (o["close"] > o["ema20"]))
        E_short = ((o["macd_hist"] < 0) & macd_rising2 & (o["roc"] < -float(p["roc_threshold"]))
                   & (o["rsi"] >= 25) & (o["rsi"] <= 45) & adx_rising & (o["adx"] > float(p["adx_min"]))
                   & (o["close"] < o["ema20"]))
        # F: Donchian breakout + ATR expansion
        atr_ma = o["atr"].rolling(int(p["bb_len"])).mean()
        F_long = ((o["close"] > o["don_hi"]) & (o["atr"] > atr_ma) & (o["close"] > o["ema_slow"]) & (o["adx"] > float(p["adx_min"])))
        F_short = ((o["close"] < o["don_lo"]) & (o["atr"] > atr_ma) & (o["close"] < o["ema_slow"]) & (o["adx"] > float(p["adx_min"])))
        # G: Stoch RSI exhaustion
        G_long = ((o["stoch_k"] > o["stoch_d"]) & (o["stoch_k"].shift(1) <= o["stoch_d"].shift(1))
                  & (o["stoch_k"].shift(1) < 0.20 * 100) & (o["rsi"] < 40) & (o["adx"] < float(p["adx_range"])))
        G_short = ((o["stoch_k"] < o["stoch_d"]) & (o["stoch_k"].shift(1) >= o["stoch_d"].shift(1))
                   & (o["stoch_k"].shift(1) > 0.80 * 100) & (o["rsi"] > 60) & (o["adx"] < float(p["adx_range"])))

        mode = str(p.get("mtf_mode", "auto")).lower()
        if mode == "trend":
            L, S = A_long, A_short
        elif mode == "bb":
            L, S = B_long, B_short
        elif mode == "squeeze":
            L, S = C_long, C_short
        elif mode == "vwap":
            L, S = D_long, D_short
        elif mode == "momentum":
            L, S = E_long, E_short
        elif mode == "donchian":
            L, S = F_long, F_short
        elif mode == "stoch":
            L, S = G_long, G_short
        elif mode == "pullback":
            prev_ema = o["ema_medium"].shift(1)
            near = (o["close"] - o["ema_medium"]).abs() <= float(p["pullback_atr"]) * o["atr"]
            trend_up = (o["htf_fast"] > o["htf_slow"]) & (o["ema_medium"] > o["ema_slow"]) & (o["close"] > o["ema_slow"])
            trend_dn = (o["htf_fast"] < o["htf_slow"]) & (o["ema_medium"] < o["ema_slow"]) & (o["close"] < o["ema_slow"])
            L = (
                trend_up & near
                & (o["low"].shift(1) <= prev_ema)
                & (o["close"] > o["ema_medium"])
                & (o["close"] > o["open"])
                & (o["rsi"] <= float(p["rsi_long_high"]))
            )
            S = (
                trend_dn & near
                & (o["high"].shift(1) >= prev_ema)
                & (o["close"] < o["ema_medium"])
                & (o["close"] < o["open"])
                & (o["rsi"] >= float(p["rsi_short_low"]))
            )
        else:  # auto regime router
            squeeze_zone = o["squeeze_recent"] & (o["adx"] >= float(p["adx_min"]))
            trend_zone = o["adx"] > float(p["adx_trend"])
            range_zone = o["adx"] < float(p["adx_range"])
            L = (squeeze_zone & (C_long | F_long)) | (trend_zone & (A_long | E_long)) | (range_zone & (B_long | D_long | G_long))
            S = (squeeze_zone & (C_short | F_short)) | (trend_zone & (A_short | E_short)) | (range_zone & (B_short | D_short | G_short))

        if bool(p.get("use_htf_filter", False)):
            L = L & above_htf
            S = S & below_htf
        raw_adx_max = p.get("adx_max_entry", 100.0)
        raw_adx_min = p.get("adx_min_entry", 0.0)
        adx_max = 100.0 if raw_adx_max is None else float(raw_adx_max)
        adx_min = 0.0 if raw_adx_min is None else float(raw_adx_min)
        if adx_max < 100:
            L = L & (o["adx"] <= adx_max)
            S = S & (o["adx"] <= adx_max)
        if adx_min > 0:
            L = L & (o["adx"] >= adx_min)
            S = S & (o["adx"] >= adx_min)
        chase = float(p.get("max_chase_atr", 0.0) or 0.0)
        if chase > 0:
            dist = (o["close"] - o["ema_medium"]).abs()
            L = L & (dist <= chase * o["atr"])
            S = S & (dist <= chase * o["atr"])
        o["long_entry"] = L.fillna(False)
        o["short_entry"] = S.fillna(False)
        return o

    @staticmethod
    def _step_exit(side, row, state, p):
        close_p = float(row["close"])
        atr = float(row.get("atr") or 0.0)
        entry = state.get("entry") or close_p
        state["entry"] = entry
        state["bars"] = int(state.get("bars", 0)) + 1
        is_long = side == "LONG"
        best = state.get("best") or entry
        best = max(best, close_p) if is_long else min(best, close_p)
        state["best"] = best

        if state.get("risk") is None:
            state["risk"] = (float(p["sl_atr_mult"]) * atr) if atr > 0 else None
        risk = state.get("risk")

        tp_r = float(p.get("tp_r", 0.0) or 0.0)
        if tp_r > 0 and risk:
            tgt = entry + tp_r * risk if is_long else entry - tp_r * risk
            if (is_long and close_p >= tgt) or ((not is_long) and close_p <= tgt):
                return (("BUYCLOSE" if is_long else "SELLCLOSE"), f"R-target {tp_r:.1f}R hit @ ${tgt:,.2f}", tgt)

        stop = state.get("stop")
        if stop is None and atr > 0:
            stop = entry - float(p["sl_atr_mult"]) * atr if is_long else entry + float(p["sl_atr_mult"]) * atr
            state["stop"] = stop

        # Excursion in R multiples, used to arm the breakeven and trailing stops.
        fav = (best - entry) if is_long else (entry - best)
        fav_r = (fav / risk) if risk else 0.0

        breakeven_r = float(p.get("breakeven_r", 0.0) or 0.0)
        if stop is not None and breakeven_r > 0 and fav_r >= breakeven_r:
            stop = max(stop, entry) if is_long else min(stop, entry)
            state["stop"] = stop

        # Only start trailing once the trade has proven itself by arm_r * risk.
        trail_arm_r = float(p.get("trail_arm_r", 0.0) or 0.0)
        if atr > 0 and (trail_arm_r <= 0 or fav_r >= trail_arm_r):
            trail = best - float(p["trail_atr_mult"]) * atr if is_long else best + float(p["trail_atr_mult"]) * atr
            if stop is not None:
                stop = max(stop, trail) if is_long else min(stop, trail)
            else:
                stop = trail
            state["stop"] = stop

        if stop is not None:
            if is_long and close_p <= stop:
                return ("BUYCLOSE", f"stop/trail hit @ ${close_p:,.2f}", close_p)
            if (not is_long) and close_p >= stop:
                return ("SELLCLOSE", f"stop/trail hit @ ${close_p:,.2f}", close_p)

        if bool(p.get("use_ema_exit", False)):
            ef, em = float(row["ema_fast"]), float(row["ema_medium"])
            if is_long and ef < em:
                return ("BUYCLOSE", f"EMA cross down @ ${close_p:,.2f}", close_p)
            if (not is_long) and ef > em:
                return ("SELLCLOSE", f"EMA cross up @ ${close_p:,.2f}", close_p)

        if state["bars"] >= int(p["max_hold_bars"]):
            return ("BUYCLOSE" if is_long else "SELLCLOSE", f"max hold {p['max_hold_bars']} bars", close_p)
        return (None, "", None)

    @classmethod
    def evaluate_latest_signal(cls, df, open_side=None, open_entry_price=None, open_entry_time=None,
                               open_stop_price=None, open_best_price=None, interval=None, **params):
        p = {**DEFAULTS, **(params or {})}
        if len(df) < 80:
            return {"signal": "NONE", "reason": "Insufficient candles for multi-strategy."}
        calc = cls._prepare(df, p)
        row = calc.iloc[-2] if len(calc) >= 2 else calc.iloc[-1]
        close_p = float(row["close"])
        if open_side in ("LONG", "SHORT"):
            open_risk = None
            if open_entry_price is not None and open_stop_price is not None:
                open_risk = abs(float(open_entry_price) - float(open_stop_price)) or None
            state = {"entry": open_entry_price, "stop": open_stop_price,
                     "risk": open_risk,
                     "best": open_best_price or open_entry_price, "bars": 0}
            hist = calc[calc.index > open_entry_time] if (open_entry_time is not None and isinstance(calc.index, pd.DatetimeIndex)) else calc.iloc[-1:]
            for _, hrow in hist.iterrows():
                sig, rsn, px = cls._step_exit(open_side, hrow, state, p)
                if sig:
                    return {"signal": sig, "reason": rsn, "price": px, "timestamp": hrow.name,
                            "active_price": close_p, "fast_ema": float(row["ema_fast"]), "slow_ema": float(row["ema_medium"])}
            return {"signal": "NONE", "reason": f"Holding {open_side}", "price": close_p, "timestamp": row.name,
                    "active_price": close_p, "fast_ema": float(row["ema_fast"]), "slow_ema": float(row["ema_medium"])}
        if bool(row["long_entry"]):
            return {"signal": "BUY", "reason": "MTF long", "price": close_p, "timestamp": row.name,
                    "active_price": close_p, "fast_ema": float(row["ema_fast"]), "slow_ema": float(row["ema_medium"]),
                    "stop_distance": float(p["sl_atr_mult"]) * float(row.get("atr") or 0) or None}
        if bool(row["short_entry"]):
            return {"signal": "SELL", "reason": "MTF short", "price": close_p, "timestamp": row.name,
                    "active_price": close_p, "fast_ema": float(row["ema_fast"]), "slow_ema": float(row["ema_medium"]),
                    "stop_distance": float(p["sl_atr_mult"]) * float(row.get("atr") or 0) or None}
        return {"signal": "NONE", "reason": "No MTF signal", "price": close_p, "timestamp": row.name,
                "active_price": close_p, "fast_ema": float(row["ema_fast"]), "slow_ema": float(row["ema_medium"])}

    @classmethod
    def run_backtest(cls, df, symbol="", qty=1.0, fee_pct=0.0005, **params):
        p = {**DEFAULTS, **(params or {})}
        calc = cls._prepare(df, p)
        open_pos = None
        trades = []
        signals = []
        cum = 0.0; peak = 0.0; mdd = 0.0; seq = 0
        for i in range(1, len(calc)):
            row = calc.iloc[i]
            ts = row.name; ts_iso = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
            close_p = float(row["close"])
            if open_pos is not None:
                sig, rsn, _ = cls._step_exit(open_pos["side"], row, open_pos["state"], p)
                if sig:
                    entry = open_pos["entry_price"]
                    gross = (close_p - entry) * qty if open_pos["side"] == "LONG" else (entry - close_p) * qty
                    net = gross - (entry + close_p) * qty * fee_pct
                    cum += net; peak = max(peak, cum); mdd = max(mdd, peak - cum)
                    cost = qty * entry
                    _pct = round(net / cost * 100.0, 2) if cost else 0.0
                    _grade = 'A' if _pct >= 2 else 'B' if _pct >= 1 else 'C' if _pct > 0 else 'D'
                    _notes = (open_pos.get("notes", "") + f" | Close: {rsn} | PnL {net:+.2f} ({_pct:+.2f}%) Grade {_grade}").strip(" |")
                    open_pos.update({"status": "CLOSED", "exit_time": ts_iso, "exit_price": round(close_p, 6),
                                     "pnl": round(net, 2), "is_win": net > 0, "exit_reason": rsn,
                                     "quantity": qty, "cost": cost, "pnl_pct": _pct,
                                     "grade": _grade, "notes": _notes})
                    trades.append(open_pos)
                    signals.append({"time": ts_iso, "signal": sig, "price": close_p, "reason": rsn, "pnl": round(net, 2)})
                    open_pos = None
            if open_pos is None:
                if bool(row["long_entry"]):
                    seq += 1
                    _en = f"Entry: LONG via {p['mtf_mode']} | ADX {float(row['adx']):.1f} RSI {float(row['rsi']):.1f} HTF {'up' if float(row['htf_fast'])>float(row['htf_slow']) else 'down'}"
                    open_pos = {"id": seq, "side": "LONG", "status": "OPEN", "entry_time": ts_iso,
                                "entry_price": round(close_p, 6), "qty": qty, "quantity": qty, "cost": qty * close_p,
                                "notes": _en, "state": {"entry": close_p, "bars": 0}}
                    signals.append({"time": ts_iso, "signal": "BUY", "price": close_p, "reason": "MTF long"})
                elif bool(row["short_entry"]):
                    seq += 1
                    _en = f"Entry: SHORT via {p['mtf_mode']} | ADX {float(row['adx']):.1f} RSI {float(row['rsi']):.1f} HTF {'up' if float(row['htf_fast'])>float(row['htf_slow']) else 'down'}"
                    open_pos = {"id": seq, "side": "SHORT", "status": "OPEN", "entry_time": ts_iso,
                                "entry_price": round(close_p, 6), "qty": qty, "quantity": qty, "cost": qty * close_p,
                                "notes": _en, "state": {"entry": close_p, "bars": 0}}
                    signals.append({"time": ts_iso, "signal": "SELL", "price": close_p, "reason": "MTF short"})
        if open_pos is not None:
            trades.append(open_pos)
        closed = [t for t in trades if t["status"] == "CLOSED"]
        wins = sum(1 for t in closed if t["is_win"])
        return {
            "summary": {"total_trades": len(closed), "open_trades": 1 if open_pos else 0,
                        "wins": wins, "losses": len(closed) - wins,
                        "win_rate": round(wins / len(closed) * 100.0, 1) if closed else 0.0,
                        "net_pnl": round(cum, 2), "max_drawdown": round(mdd, 2),
                        "signals_generated": len(signals), "qty": qty},
            "recent_trades": list(reversed(trades)),
            "recent_signals": list(reversed(signals)),
        }
