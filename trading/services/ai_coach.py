"""AI trade coach for the strategy simulator.

Builds a complete textual log of a simulation and asks Gemini (with the chart
screenshots) to diagnose mistakes and propose parameter improvements.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
import time
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple


MODEL_CANDIDATES = ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-flash-lite-latest")
MIME_IMAGE_PREFIX = "data:image/"


PARAM_SPECS: Dict[str, Dict[str, Tuple[Any, Optional[float], Optional[float]]]] = {
    "stddev": {
        "deviation_factor": (float, 0.2, 3.0),
        "chunk_size": (int, 20, 1000),
        "rolling": (bool, None, None),
        "min_degree": (float, 5.0, 85.0),
        "use_slope": (bool, None, None),
        "slope_lookback": (int, 10, 200),
        "entry_vwap_window": (int, 3, 200),
        "exit_vwap_window": (int, 3, 200),
        "entry_confirm_bars": (int, 0, 5),
        "exit_confirm_bars": (int, 0, 5),
        "exit_body_multiplier": (float, 0.1, 3.0),
        "stop_loss_sigma": (float, 0.5, 2.0),
        "profit_arm_sigma": (float, 0.5, 2.0),
        "profit_giveback_sigma": (float, 0.1, 0.5),
        "slope_decay_deg": (float, 5.0, 60.0),
        "exit_trend_gate": (int, 1, 5),
    },
    "renko": {
        "brick_multiplier": (float, 0.5, 4.0),
        "entry_bricks": (int, 1, 4),
        "exit_bricks": (int, 1, 3),
        "htf_vwap_window": (int, 6, 60),
        "entry_vwap_window": (int, 5, 60),
        "tp_atr_mult": (float, 0.5, 8.0),
        "sl_atr_mult": (float, 0.5, 4.0),
        "breakeven_wait_min": (int, 0, 120),
        "breakeven_min_bricks": (float, 0.0, 2.0),
        "stop_loss_bricks": (float, 0.0, 4.0),
        "profit_arm_bricks": (float, 0.0, 6.0),
        "profit_giveback_bricks": (float, 0.0, 3.0),
        "max_entry_dist_bricks": (float, 0.0, 4.0),
    },
    "vwap": {
        "vwap_window": (int, 5, 200),
        "deviation_factor": (float, 0.05, 2.0),
        "tp_pct": (float, 0.1, 5.0),
        "sl_pct": (float, 0.05, 3.0),
    },
    "ema": {
        "fast_ema_period": (int, 2, 50),
        "slow_ema_period": (int, 5, 200),
        "vslow_ema_period": (int, 10, 400),
    },
}
PARAM_SPECS["multi_timeframe"] = {
    "ema_fast": (int, 2, 50),
    "ema_medium": (int, 5, 100),
    "ema_slow": (int, 10, 300),
    "adx_period": (int, 5, 50),
    "adx_trend": (float, 5.0, 60.0),
    "adx_range": (float, 5.0, 60.0),
    "adx_min": (float, 5.0, 50.0),
    "adx_min_entry": (float, 0.0, 50.0),
    "adx_max_entry": (float, 10.0, 100.0),
    "rsi_period": (int, 2, 50),
    "rsi7_period": (int, 2, 50),
    "rsi_long_low": (float, 10.0, 90.0),
    "rsi_long_high": (float, 10.0, 90.0),
    "rsi_short_low": (float, 10.0, 90.0),
    "rsi_short_high": (float, 10.0, 90.0),
    "atr_period": (int, 2, 50),
    "sl_atr_mult": (float, 0.5, 10.0),
    "trail_atr_mult": (float, 0.5, 10.0),
    "max_hold_bars": (int, 2, 200),
    "trail_arm_r": (float, 0.0, 5.0),
    "breakeven_r": (float, 0.0, 5.0),
    "tp_r": (float, 0.0, 10.0),
    "htf_ema_fast": (int, 2, 200),
    "htf_ema_slow": (int, 2, 400),
    "bb_len": (int, 5, 100),
    "bb_std": (float, 0.5, 4.0),
    "kc_mult": (float, 0.5, 5.0),
    "donchian_len": (int, 5, 200),
    "squeeze_bars": (int, 1, 20),
    "squeeze_lookback": (int, 2, 50),
    "vwap_window": (int, 2, 200),
    "vwap_dev": (float, 0.5, 5.0),
    "roc_window": (int, 1, 50),
    "roc_threshold": (float, 0.0, 5.0),
    "macd_fast": (int, 2, 50),
    "macd_slow": (int, 2, 100),
    "macd_signal": (int, 2, 50),
    "stoch_rsi_len": (int, 2, 50),
    "stoch_k": (int, 1, 10),
    "stoch_d": (int, 1, 10),
}
PARAM_SPECS["vwap_both"] = PARAM_SPECS["vwap"]

REMOVABLE_KEYS = {"profit_lock_sigma", "profit_lock_gap_sigma", "trail_sigma", "slope_exit_mid_confirm"}

PARAM_LABELS = {
    "deviation_factor": "Deviation σ multiplier",
    "chunk_size": "Regression chunk size",
    "rolling": "Rolling vs static bands",
    "min_degree": "Minimum slope angle (degrees)",
    "use_slope": "Slope filter on/off",
    "slope_lookback": "Slope lookback bars",
    "entry_vwap_window": "Entry VWAP window",
    "exit_vwap_window": "Exit VWAP window (separate from entry)",
    "entry_confirm_bars": "Entry confirmation bars",
    "exit_confirm_bars": "Exit confirmation bars",
    "exit_body_multiplier": "Exit strong-candle body × average",
    "stop_loss_sigma": "Catastrophe stop (σ)",
    "profit_arm_sigma": "Profit-guard arm (σ)",
    "profit_giveback_sigma": "Profit-guard give-back (σ)",
    "slope_decay_deg": "Slope-decay gate (degrees from entry)",
    "exit_trend_gate": "VWAP-exit trend gate (0=off,1=flip,2=decay,3=below-min,4=losers-only,5=VWAP-exit disabled)",
    "vwap_window": "VWAP window",
    "tp_pct": "Take profit %",
    "sl_pct": "Stop loss %",
    "fast_ema_period": "Fast EMA period",
    "slow_ema_period": "Slow EMA period",
    "vslow_ema_period": "VSlow EMA period",
}


def _strategy_key(bot) -> str:
    strat = str(getattr(bot, "strategy_type", "ema") or "ema").lower()
    return strat if strat in PARAM_SPECS else "ema"


def _fmt(value: Any, digits: int = 2) -> str:
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return "-"


def _trade_stats(
    trade: Dict[str, Any],
    time_index: Dict[str, int],
    closes: List[float],
    n: int,
    post_bars: int = 20,
) -> Dict[str, float]:
    entry_t = trade.get("entry_time")
    exit_t = trade.get("exit_time")
    entry_i = time_index.get(entry_t)
    empty = {
        "peak": 0.0, "mfe": 0.0, "mae": 0.0, "post_fav": 0.0,
        "post_adv": 0.0, "bars": 0.0, "capture": 0.0,
    }
    if entry_i is None:
        return empty
    exit_i = time_index.get(exit_t) if exit_t else None
    end = exit_i if exit_i is not None else n - 1
    end = max(entry_i, min(n - 1, end))
    entry_p = float(trade.get("entry_price") or 0.0)
    exit_p = trade.get("exit_price")
    if exit_p is None and end < len(closes):
        exit_p = closes[end]
    exit_p = float(exit_p or entry_p)
    qty = float(trade.get("quantity") or 0.0) or 1.0
    is_short = str(trade.get("side", "")).upper() == "SHORT"
    mfe = 0.0
    mae = 0.0
    for k in range(entry_i, end + 1):
        px = closes[k] if k < len(closes) else None
        if px is None:
            continue
        pnl = (entry_p - float(px)) * qty if is_short else (float(px) - entry_p) * qty
        if pnl > mfe:
            mfe = pnl
        if pnl < mae:
            mae = pnl
    post_fav = 0.0
    post_adv = 0.0
    for k in range(end + 1, min(n, end + 1 + post_bars)):
        px = closes[k] if k < len(closes) else None
        if px is None:
            continue
        move = (exit_p - float(px)) * qty if is_short else (float(px) - exit_p) * qty
        if move > post_fav:
            post_fav = move
        if -move > post_adv:
            post_adv = -move
    realized = float(trade.get("pnl") or 0.0)
    capture = (realized / mfe * 100.0) if mfe > 0 else 0.0
    return {
        "peak": mfe,
        "mfe": mfe,
        "mae": mae,
        "post_fav": post_fav,
        "post_adv": post_adv,
        "bars": float(end - entry_i),
        "capture": capture,
    }


def _exit_kind(notes: str) -> str:
    text = (notes or "").lower()
    if "profit guard" in text:
        return "PROFIT_GUARD"
    if "reversal" in text:
        return "REVERSAL"
    if "catastrophe" in text or "stop" in text:
        return "CATASTROPHE_SL"
    return "OTHER"


def build_simulation_log(bot, result: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None, removals: Optional[List[str]] = None) -> str:
    chart = result.get("chart") or {}
    summary = result.get("summary") or {}
    sim_meta = result.get("sim_meta") or {}
    trades = list(result.get("recent_trades") or [])
    signals = list(result.get("recent_signals") or [])
    pivots = list(chart.get("pivots") or [])
    timestamps = list(chart.get("timestamps") or [])
    closes = [float(v) for v in (chart.get("close") or []) if v is not None]
    n = len(timestamps)
    time_index = {ts: i for i, ts in enumerate(timestamps)}
    params = dict(getattr(bot, "strategy_params", None) or {})
    for key, value in (overrides or {}).items():
        if key not in ("interval", "qty"):
            params[key] = value
    for key in (removals or []):
        params.pop(key, None)

    closed = [t for t in trades if t.get("status") == "CLOSED" and t.get("pnl") is not None]
    pnls = [float(t["pnl"]) for t in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (999.0 if gross_win > 0 else 0.0)
    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(losses) / len(losses)) if losses else 0.0

    peak_rows = []
    total_mfe = 0.0
    total_realized = 0.0
    total_post_fav = 0.0
    total_post_adv = 0.0
    early_exits = 0
    for trade in sorted(closed, key=lambda t: t.get("entry_time") or ""):
        stats = _trade_stats(trade, time_index, closes, n)
        pnl = float(trade.get("pnl") or 0.0)
        giveback = max(0.0, stats["mfe"] - pnl) if stats["mfe"] > 0 else 0.0
        total_mfe += stats["mfe"]
        total_realized += pnl
        total_post_fav += stats["post_fav"]
        total_post_adv += stats["post_adv"]
        entry_p = float(trade.get("entry_price") or 0.0)
        qty = float(trade.get("quantity") or 0.0) or 1.0
        if stats["post_fav"] > 0.002 * entry_p * qty:
            early_exits += 1
        peak_rows.append((trade, stats, giveback))

    source = str(sim_meta.get("source") or "backtest").lower()
    lines: List[str] = []
    lines.append("=== EXECUTED TRADES LOG ===" if source == "trades" else "=== SIMULATION LOG ===")
    lines.append(f"Source: {'actual executed trades' if source == 'trades' else 'strategy backtest'}")
    lines.append(f"Generated: {datetime.utcnow().isoformat()}Z")
    lines.append(f"Symbol: {sim_meta.get('symbol') or chart.get('symbol') or bot.symbol}")
    lines.append(f"Interval: {sim_meta.get('interval') or chart.get('interval') or bot.interval}")
    lines.append(f"Strategy: {sim_meta.get('strategy') or chart.get('strategy') or bot.strategy_type}")
    lines.append(f"Qty per trade: {_fmt(sim_meta.get('qty'), 6)}   Fee: {_fmt(sim_meta.get('fee_pct'), 4)}%")
    lines.append(f"Parameters: {json.dumps(params, sort_keys=True, default=str)}")
    lines.append("")
    lines.append("--- SUMMARY ---")
    lines.append(
        f"Closed trades={summary.get('total_trades', len(closed))} open={summary.get('open_trades', 0)} "
        f"wins={summary.get('wins', len(wins))} losses={summary.get('losses', len(losses))} "
        f"win_rate={_fmt(summary.get('win_rate'))}%"
    )
    lines.append(
        f"Net PnL=${_fmt(summary.get('net_pnl'))} max_drawdown=${_fmt(summary.get('max_drawdown'))} "
        f"avg_win=${_fmt(avg_win)} avg_loss=${_fmt(avg_loss)} profit_factor={_fmt(profit_factor)}"
    )
    lines.append(
        f"MFF sum=${_fmt(total_mfe)} realized=${_fmt(total_realized)} "
        f"capture={_fmt(100.0 * total_realized / total_mfe if total_mfe > 0 else 0.0)}% "
        f"| post-exit favorable=${_fmt(total_post_fav)} post-exit adverse=${_fmt(total_post_adv)} "
        f"| early exits={early_exits}/{len(closed)}"
    )
    lines.append(f"Candles tested: {summary.get('candles_tested')}   Signals: {summary.get('signals_generated')}")
    lines.append("")

    lines.append("--- TRADE DETAIL (chronological) ---")
    if not peak_rows:
        lines.append("No closed trades.")
    for trade, stats, giveback in peak_rows:
        notes = str(trade.get("notes") or "")
        notes = notes[:600]
        lines.append(
            f"#{trade.get('id')} {trade.get('side')} entry {trade.get('entry_time')} @ ${_fmt(trade.get('entry_price'))} "
            f"-> exit {trade.get('exit_time')} @ ${_fmt(trade.get('exit_price'))} "
            f"| PnL ${_fmt(trade.get('pnl'))} ({_fmt(trade.get('pnl_pct'))}%) "
            f"| MFE ${_fmt(stats['mfe'])} MAE ${_fmt(stats['mae'])} capture {_fmt(stats['capture'])}% "
            f"| post-exit +${_fmt(stats['post_fav'])} / -${_fmt(stats['post_adv'])} over 20 bars "
            f"| held {int(stats['bars'])} bars | exit={_exit_kind(notes)} | give-back ${_fmt(giveback)}"
        )
        if notes:
            lines.append(f"    log: {notes}")
    open_trades = [t for t in trades if t.get("status") == "OPEN"]
    for trade in open_trades:
        lines.append(
            f"#{trade.get('id')} {trade.get('side')} OPEN entry {trade.get('entry_time')} @ ${_fmt(trade.get('entry_price'))}"
        )
    lines.append("")

    signal_counts: Dict[str, int] = {}
    for sig in signals:
        key = str(sig.get("signal") or "NONE")
        signal_counts[key] = signal_counts.get(key, 0) + 1
    lines.append("--- SIGNALS ---")
    lines.append(", ".join(f"{k}={v}" for k, v in sorted(signal_counts.items())) or "none")
    lines.append("")

    high_pivots = [p for p in pivots if p.get("kind") == "high"]
    low_pivots = [p for p in pivots if p.get("kind") == "low"]
    lines.append("--- ±2σ PIVOTS ---")
    lines.append(f"high pivots={len(high_pivots)} low pivots={len(low_pivots)}")
    for p in pivots[-10:]:
        lines.append(
            f"{p.get('kind')} {p.get('timestamp') or p.get('time')} @ ${_fmt(p.get('price'))}"
        )
    return "\n".join(lines)


def sanitize_param_suggestions(bot, suggestions: Any) -> Dict[str, Any]:
    if not isinstance(suggestions, dict):
        return {}
    spec = PARAM_SPECS[_strategy_key(bot)]
    cleaned: Dict[str, Any] = {}
    for key, raw in suggestions.items():
        if key not in spec:
            continue
        kind, lo, hi = spec[key]
        try:
            if kind is bool:
                if isinstance(raw, bool):
                    value = raw
                else:
                    value = str(raw).strip().lower() in ("1", "true", "yes", "on")
            elif kind is int:
                value = int(round(float(raw)))
                if lo is not None:
                    value = max(int(lo), value)
                if hi is not None:
                    value = min(int(hi), value)
            else:
                value = float(raw)
                if lo is not None:
                    value = max(float(lo), value)
                if hi is not None:
                    value = min(float(hi), value)
                value = round(value, 4)
        except (TypeError, ValueError):
            continue
        cleaned[key] = value
    return cleaned


def _param_help(bot) -> str:
    spec = PARAM_SPECS[_strategy_key(bot)]
    parts = []
    for key, (kind, lo, hi) in spec.items():
        label = PARAM_LABELS.get(key, key)
        if kind is bool:
            parts.append(f"- {key} ({label}): true/false")
        else:
            parts.append(f"- {key} ({label}): {kind.__name__}, range {lo}..{hi}")
    return "\n".join(parts)


def _strategy_description(strategy: str) -> str:
    if strategy in ("vwap", "vwap_both"):
        return (
            "VWAP spread strategy: entries on Gaussian-smoothed spread extrema, "
            "exits on take-profit / stop-loss percentages."
        )
    if strategy == "ema":
        return (
            "EMA pullback strategy: BUY on a red->green reversal touching the slow EMA above "
            "the VSlow trend; SELL the mirror; exits on trailing stop / second-last candle close."
        )
    return (
        "StdDev regression strategy: trend-following entries on an entry-VWAP crossover, "
        "confirmed on the next candle and gated by the slope angle. Exits use a separate "
        "exit-VWAP window (different from the entry VWAP) confirmed on the next candle. When the "
        "opposite side's confirmed entry also exists, the position flips. A tight profit-guard "
        "trail (default arm=1.2σ, give-back=0.25σ) and a strict 1.0σ stop loss (-1σ for LONG, "
        "+1σ for SHORT; never wide 3σ/4σ stops) also close trades. The exit_trend_gate keeps "
        "the fast exit-VWAP cross from cutting a still-valid trend: 0=off, 1=slope flip, "
        "2=slope decay, 3=below minimum angle, 4=cut losers only, 5=VWAP exit disabled "
        "(stop + profit guard only). Heikin-Ashi candles are used."
    )


def image_part(data_url: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(data_url, str) or not data_url.startswith(MIME_IMAGE_PREFIX):
        return None
    header, _, b64 = data_url.partition(",")
    if not b64 or len(b64) > 6_000_000:
        return None
    mime = header[5:].split(";")[0] or "image/png"
    return {"inline_data": {"mime_type": mime, "data": b64}}


def _call_gemini(parts: List[Dict[str, Any]], max_output_tokens: int = 4096, models: Optional[Tuple[str, ...]] = None) -> Tuple[str, str]:
    key = os.getenv("GEMINI_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_KEY is not configured.")
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "maxOutputTokens": int(max_output_tokens),
        },
    }
    data = json.dumps(payload).encode("utf-8")
    last_error = "AI request failed."
    for model in (models or MODEL_CANDIDATES):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(4):
            req = urllib.request.Request(
                url,
                data=data,
                headers={"Content-Type": "application/json", "x-goog-api-key": key},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                text = ""
                for candidate in body.get("candidates", []):
                    for part in (candidate.get("content") or {}).get("parts", []) or []:
                        if isinstance(part.get("text"), str):
                            text += part["text"]
                if not text:
                    last_error = "AI returned an empty response."
                    if attempt < 3:
                        time.sleep(5 * (attempt + 1))
                        continue
                    break
                return text, model
            except urllib.error.HTTPError as exc:
                try:
                    detail = exc.read().decode("utf-8")[:300]
                except Exception:
                    detail = ""
                last_error = f"AI HTTP {exc.code}: {detail}"
                if exc.code in (429, 500, 502, 503, 504) and attempt < 3:
                    # The coach is busy; wait for capacity instead of dropping the run.
                    time.sleep(5 * (attempt + 1))
                    continue
                break
            except Exception as exc:
                last_error = f"AI request error: {exc}"
                if attempt < 3:
                    time.sleep(5 * (attempt + 1))
                    continue
                break
    raise RuntimeError(last_error)


def _parse_report(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        report = json.loads(cleaned)
    except json.JSONDecodeError:
        report = {"diagnosis": text.strip()[:2000], "mistakes": [], "suggested_changes": {}}
    if not isinstance(report, dict):
        report = {"diagnosis": text.strip()[:2000], "mistakes": [], "suggested_changes": {}}
    report.setdefault("diagnosis", "")
    report.setdefault("mistakes", [])
    report.setdefault("exit_analysis", "")
    report.setdefault("suggested_changes", {})
    report.setdefault("parameters_to_add", {})
    report.setdefault("parameters_to_remove", [])
    report.setdefault("expected_effect", "")
    return report


def analyze_simulation(
    bot,
    result: Dict[str, Any],
    log: str,
    image_parts: Iterable[Optional[Dict[str, Any]]],
    user_note: str = "",
) -> Dict[str, Any]:
    strat = _strategy_key(bot)
    sim_meta = result.get("sim_meta") or {}
    source = str(sim_meta.get("source") or "backtest").lower()
    subject = "these actual executed trades" if source == "trades" else "this backtest"
    core_principles = ""
    if strat == "stddev":
        core_principles = """Core StdDev risk & trailing principles (MUST follow):
- Default stop_loss_sigma is 1.0 (-1σ for LONG, +1σ for SHORT). Never suggest wide stops like 3.0σ or 4.0σ (max 2.0σ).
- Keep a tight trailing target: profit_arm_sigma around 1.0-1.5σ and profit_giveback_sigma around 0.15-0.35σ (max 0.5σ) so winners lock in profit quickly.
"""
    prompt = f"""You are a senior quantitative trading coach and risk manager.
Analyze {subject} and find concrete mistakes that hurt profitability. Be honest and specific.

Instrument: {sim_meta.get('symbol') or bot.symbol} {sim_meta.get('interval') or bot.interval}
Strategy: {strat}
Strategy rules: {_strategy_description(strat)}

The attached images (when present) are:
1. The price chart with the bands, pivot triangles and trade markers.
2. The actual-vs-peak cumulative profit curve (actual solid, peak dashed, gap = profit given back).
3. (Optional) A screenshot uploaded by the user for extra context.

User feedback and instructions (treat these as high priority where consistent with the data):
{user_note or "none"}

{core_principles}
Tune ONLY these parameters (do not propose code changes). Keep changes modest and justified:
{_param_help(bot)}

Return JSON ONLY with this shape:
{{
  "diagnosis": "2-5 sentence summary of what is going wrong or right",
  "mistakes": ["specific mistake 1", "specific mistake 2"],
  "exit_analysis": "where we left trades too early or too late, using the MFE/MAE and post-exit fields",
  "suggested_changes": {{"param_key": value}},
  "parameters_to_add": {{"param_key": value}},
  "parameters_to_remove": ["unused_param_key"],
  "expected_effect": "what should improve and why"
}}

Primary goal: maximize net profit while keeping drawdown controlled. Focus on exit quality:
use the MFE/MAE/capture and post-exit continuation columns to decide whether trades were
left too early, too late, or held too long. You may ADD missing tunable parameters and REMOVE
obsolete ones. Only remove keys from: {sorted(REMOVABLE_KEYS)}. Additions must use the allowed keys above.
Avoid overfitting; prefer changes that address repeated patterns in the trade log, not one trade.
Here is the complete simulation log:

{log}
"""
    parts: List[Dict[str, Any]] = [{"text": prompt}]
    for image in image_parts:
        if image:
            parts.append(image)
    text, model = _call_gemini(parts)
    report = _parse_report(text)
    report["model"] = model
    report["suggested_changes"] = sanitize_param_suggestions(bot, report.get("suggested_changes"))
    report["parameters_to_add"] = sanitize_param_suggestions(bot, report.get("parameters_to_add"))
    removals = report.get("parameters_to_remove")
    if not isinstance(removals, list):
        removals = []
    report["parameters_to_remove"] = [k for k in removals if isinstance(k, str) and k in REMOVABLE_KEYS]
    return report


def _merged_params(bot, overrides: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(getattr(bot, "strategy_params", None) or {})
    if _strategy_key(bot) == "ema":
        merged.setdefault("fast_ema_period", getattr(bot, "fast_ema_period", 20))
        merged.setdefault("slow_ema_period", getattr(bot, "slow_ema_period", 50))
        merged.setdefault("vslow_ema_period", getattr(bot, "vslow_ema_period", 50))
    for key, value in (overrides or {}).items():
        if key in ("interval", "qty"):
            continue
        merged[key] = value
    return merged


def _run_mtf(df, symbol: str, params: Dict[str, Any], qty: float, fee_pct: float):
    from trading.services.multi_timeframe_strategy_service import MultiTimeframeStrategyService

    allowed = set(MultiTimeframeStrategyService.DEFAULT_PARAMS)
    mtf = {k: v for k, v in (params or {}).items() if k in allowed}
    return MultiTimeframeStrategyService.run_backtest(df, symbol=symbol, qty=qty, fee_pct=fee_pct, **mtf)


def _run_vwap(df, symbol: str, params: Dict[str, Any], qty: float, fee_pct: float):
    from trading.services.vwap_strategy_service import VwapStrategyService

    return VwapStrategyService.run_backtest(
        df,
        symbol=symbol,
        vwap_window=int(params.get("vwap_window", 21)),
        deviation_factor=float(params.get("deviation_factor", 0.3)),
        takeprofit_pct=float(params.get("tp_pct", 1.0)) / 100.0,
        stoploss_pct=float(params.get("sl_pct", 0.3)) / 100.0,
        qty=qty,
        fee_pct=fee_pct,
        allow_short=True,
    )


def _run_ema(df, symbol: str, params: Dict[str, Any], qty: float, fee_pct: float):
    from trading.services.strategy_service import StrategyService

    return StrategyService.run_backtest(
        df,
        symbol=symbol,
        fast_period=max(1, int(params.get("fast_ema_period", 20))),
        slow_period=max(1, int(params.get("slow_ema_period", 50))),
        vslow_period=max(1, int(params.get("vslow_ema_period", 50))),
        qty=qty,
        fee_pct=fee_pct,
    )


def _run_stddev(df, symbol: str, params: Dict[str, Any], qty: float, fee_pct: float):
    from trading.services.std_dev_strategy_service import StdDevStrategyService

    return StdDevStrategyService.run_backtest(
        df,
        symbol=symbol,
        deviation_factor=float(params.get("deviation_factor", 1.4)),
        chunk_size=int(params.get("chunk_size", 500)),
        rolling=bool(params.get("rolling", True)),
        min_degree=float(params.get("min_degree", 45.0)),
        use_slope=bool(params.get("use_slope", True)),
        slope_lookback=int(params.get("slope_lookback", 50)),
        entry_vwap_window=int(params.get("entry_vwap_window", 21)),
        exit_vwap_window=int(params.get("exit_vwap_window", 9)),
        entry_confirm_bars=int(params.get("entry_confirm_bars", 1)),
        exit_confirm_bars=int(params.get("exit_confirm_bars", 1)),
        exit_body_multiplier=float(params.get("exit_body_multiplier", 0.75)),
        htf_vwap_timeframe=str(params.get("htf_vwap_timeframe", "1h")),
        vwap_state_entry=bool(params.get("vwap_state_entry", False)),
        use_adx=bool(params.get("use_adx", False)),
        adx_threshold=float(params.get("adx_threshold", 20.0)),
        adx_period=int(params.get("adx_period", 14)),
        entry_buffer_sigma=float(params.get("entry_buffer_sigma", 0.0)),
        band_cross_sigma=float(params.get("band_cross_sigma", 0.0)),
        stop_loss_sigma=float(params.get("stop_loss_sigma", 1.0)),
        slope_decay_deg=float(params.get("slope_decay_deg", 20.0)),
        profit_arm_sigma=float(params.get("profit_arm_sigma", 1.2)),
        profit_giveback_sigma=float(params.get("profit_giveback_sigma", 0.25)),
        exit_trend_gate=int(params.get("exit_trend_gate", 1)),
        qty=qty,
        fee_pct=fee_pct,
        chart_tail_n=200,
    )


def _run_renko(df, symbol: str, params: Dict[str, Any], qty: float, fee_pct: float):
    from trading.services.renko_strategy_service import RenkoStrategyService

    return RenkoStrategyService.run_backtest(
        df,
        symbol=symbol,
        renko_timeframe=str(params.get("renko_timeframe", "3min")),
        brick_multiplier=float(params.get("brick_multiplier", 2.0)),
        entry_bricks=int(params.get("entry_bricks", 2)),
        exit_bricks=int(params.get("exit_bricks", 2)),
        htf_vwap_timeframe=str(params.get("htf_vwap_timeframe", "15min")),
        htf_vwap_window=int(params.get("htf_vwap_window", 18)),
        entry_vwap_window=int(params.get("entry_vwap_window", 18)),
        tp_atr_mult=float(params.get("tp_atr_mult", 0.0)),
        sl_atr_mult=float(params.get("sl_atr_mult", 0.0)),
        breakeven_wait_min=int(params.get("breakeven_wait_min", 0)),
        breakeven_min_bricks=float(params.get("breakeven_min_bricks", 0.25)),
        stop_loss_bricks=float(params.get("stop_loss_bricks", 2.0)),
        profit_arm_bricks=float(params.get("profit_arm_bricks", 2.0)),
        profit_giveback_bricks=float(params.get("profit_giveback_bricks", 1.0)),
        max_entry_dist_bricks=float(params.get("max_entry_dist_bricks", 0.0)),
        qty=qty,
        fee_pct=fee_pct,
        chart_tail_n=300,
    )


def _score(result: Dict[str, Any]) -> Tuple[float, float]:
    summary = result.get("summary") or {}
    net = float(summary.get("net_pnl") or 0.0)
    drawdown = float(summary.get("max_drawdown") or 0.0)
    return net - 0.10 * drawdown, net


def _clamp_value(key: str, value: Any, spec: Dict[str, Tuple[Any, Any, Any]]) -> Any:
    kind, lo, hi = spec[key]
    if kind is bool:
        return bool(value)
    if kind is int:
        value = int(round(float(value)))
        return max(int(lo), min(int(hi), value)) if lo is not None else value
    value = float(value)
    if lo is not None:
        value = max(float(lo), value)
    if hi is not None:
        value = min(float(hi), value)
    return round(value, 4)


def validate_suggestions(
    bot,
    df,
    overrides: Dict[str, Any],
    suggestions: Dict[str, Any],
    additions: Dict[str, Any],
    removals: List[str],
    qty: float,
    fee_pct: float,
) -> Dict[str, Any]:
    """Backtest the AI proposal plus nearby tweaks; keep only what improves max profit."""
    original = _merged_params(bot, overrides)
    strategy = _strategy_key(bot)
    runners = {
        "stddev": _run_stddev,
        "renko": _run_renko,
        "multi_timeframe": _run_mtf,
        "vwap": _run_vwap,
        "vwap_both": _run_vwap,
        "ema": _run_ema,
    }
    runner = runners.get(strategy)
    if df is None or len(df) < 50 or runner is None:
        return {
            "changes": dict(suggestions or {}),
            "additions": dict(additions or {}),
            "removals": list(removals or []),
            "after_summary": None,
            "improved": False,
            "tested": 0,
        }

    spec = PARAM_SPECS[strategy]
    removals = [k for k in (removals or []) if k in REMOVABLE_KEYS]
    suggestions = sanitize_param_suggestions(bot, suggestions or {})
    additions = sanitize_param_suggestions(bot, additions or {})
    try:
        baseline_result = runner(df, bot.symbol, original, qty, fee_pct)
    except Exception:
        return {"changes": {}, "additions": {}, "removals": [], "after_summary": None, "improved": False, "tested": 0}
    baseline_score = _score(baseline_result)

    proposed = dict(original)
    for key in removals:
        proposed.pop(key, None)
    for key, value in additions.items():
        proposed[key] = value
    for key, value in (suggestions or {}).items():
        if key not in removals:
            proposed[key] = value
    if strategy == "stddev":
        proposed.setdefault("exit_trend_gate", 1)
        proposed.setdefault("slope_decay_deg", 20.0)

    candidates: List[Dict[str, Any]] = [proposed]
    tweaks = {
        "brick_multiplier": [-0.5, -0.25, 0.25, 0.5, 1.0],
        "entry_bricks": [-1, 1],
        "exit_bricks": [-1, 1],
        "htf_vwap_window": [-6, -3, 3, 6, 12],
        "tp_atr_mult": [-1.0, -0.5, 0.5, 1.0],
        "sl_atr_mult": [-0.5, 0.5],
        "breakeven_wait_min": [15, 30],
        "stop_loss_bricks": [-1.0, -0.5, 0.5, 1.0],
        "profit_arm_bricks": [-0.5, -0.25, 0.25, 0.5],
        "profit_giveback_bricks": [-0.25, -0.15, 0.15, 0.25],
        "max_entry_dist_bricks": [-0.5, -0.25, 0.25, 0.5],
        "profit_arm_sigma": [-0.3, -0.15, 0.15, 0.3],
        "profit_giveback_sigma": [-0.1, -0.05, 0.05, 0.1],
        "stop_loss_sigma": [-0.25, 0.25],
        "min_degree": [-10.0, -5.0, 5.0, 10.0],
        "deviation_factor": [-0.3, -0.15, 0.15, 0.3],
        "slope_lookback": [-20, -10, 10, 20],
        "entry_vwap_window": [-5, -2, 2, 5],
        "exit_vwap_window": [-4, -2, 2, 4],
        "entry_confirm_bars": [-1, 1],
        "exit_confirm_bars": [-1, 1],
        "exit_body_multiplier": [-0.2, 0.2],
        "slope_decay_deg": [-10.0, -5.0, 5.0, 10.0],
        "chunk_size": [-100, 100],
        "fast_ema_period": [-5, -2, 2, 5],
        "slow_ema_period": [-10, -5, 5, 10],
        "vslow_ema_period": [-20, -10, 10, 20],
        "vwap_window": [-5, -2, 2, 5],
        "tp_pct": [-0.2, -0.1, 0.1, 0.2],
        "sl_pct": [-0.1, -0.05, 0.05, 0.1],
    }
    for key, deltas in tweaks.items():
        if key not in proposed or key not in spec:
            continue
        for delta in deltas:
            try:
                value = _clamp_value(key, float(proposed[key]) + delta, spec)
            except (TypeError, ValueError):
                continue
            candidate = dict(proposed)
            candidate[key] = value
            candidates.append(candidate)
    for key in ("use_slope", "rolling"):
        if key in proposed:
            candidate = dict(proposed)
            candidate[key] = not bool(proposed[key])
            candidates.append(candidate)
    if "exit_trend_gate" in proposed:
        for mode in range(1, 6):
            if mode == int(proposed.get("exit_trend_gate", 1) or 1):
                continue
            candidate = dict(proposed)
            candidate["exit_trend_gate"] = mode
            candidates.append(candidate)

    best_params = original
    best_result = baseline_result
    best_score = baseline_score
    tested = 0
    for candidate in candidates:
        tested += 1
        try:
            result = runner(df, bot.symbol, candidate, qty, fee_pct)
        except Exception:
            continue
        score = _score(result)
        if score > best_score:
            best_score = score
            best_params = candidate
            best_result = result

    improved = best_params is not original and best_score > baseline_score
    if not improved:
        return {
            "changes": {},
            "additions": {},
            "removals": [],
            "after_summary": baseline_result.get("summary") or {},
            "improved": False,
            "tested": tested,
        }
    changes = {
        k: v for k, v in best_params.items()
        if original.get(k) != v and k not in removals
    }
    added = {k: v for k, v in changes.items() if k not in original}
    removed = [k for k in removals if original.get(k) is not None and k not in best_params]
    return {
        "changes": changes,
        "additions": added,
        "removals": removed,
        "after_summary": best_result.get("summary") or {},
        "improved": True,
        "tested": tested,
    }
