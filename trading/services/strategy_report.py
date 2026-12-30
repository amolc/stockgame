"""Three-hour strategy report: open positions, closed trades, grades and AI review."""

from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import Q
from django.utils import timezone
from django.utils.html import escape

from trading.models import AIAnalysisLog, BotConfig, SignalLog, Trade
from trading.services.binance_service import BinanceService
from trading.services.strategy_runtime import _summary

logger = logging.getLogger(__name__)

STRATEGY_DEFS = (
    ("stddev", "Ai Standard Deviation Regression", "stddev", "[StdDev]"),
    ("renko", "Ai Renko + HTF VWAP", "renko", "[Renko]"),
    ("multi_timeframe", "Ai Multi-Timeframe Trend", "multitime", "[MTF"),
)
STRATEGY_KEYS = tuple(key for key, _, _, _ in STRATEGY_DEFS)
GRADE_ORDER = ("A", "B", "C", "D")


def grade_for_pct(pct: Optional[float]) -> str:
    """A/B/C/D grade used by the strategy backtests and this report."""
    if pct is None:
        return "–"
    if pct >= 2.0:
        return "A"
    if pct >= 1.0:
        return "B"
    if pct > 0.0:
        return "C"
    return "D"


def _pct(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _duration(start, end=None) -> str:
    if not start:
        return "–"
    end = end or timezone.now()
    total = int((end - start).total_seconds())
    if total < 0:
        total = 0
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins and not days:
        parts.append(f"{mins}m")
    return " ".join(parts) or "<1m"


def _entry_reason(trade: Trade) -> str:
    """Use the stored trade notes; avoids one SignalLog query per trade."""
    lines = [line for line in (trade.notes or "").splitlines() if line.strip()]
    return lines[0][:500] if lines else ""


def _exit_reason(trade: Trade) -> str:
    lines = [line for line in (trade.notes or "").splitlines() if line.strip()]
    return lines[-1][:500] if lines else ""


_PRICE_CACHE: Dict[str, float] = {}
_PUBLIC_CLIENT: Optional[BinanceService] = None


def _public_client() -> BinanceService:
    global _PUBLIC_CLIENT
    if _PUBLIC_CLIENT is None:
        _PUBLIC_CLIENT = BinanceService(
            allow_env_credentials=False, demo=False, testnet=False, market="futures"
        )
    return _PUBLIC_CLIENT


def _current_price(bot: BotConfig) -> Optional[float]:
    sym = (bot.symbol or "").upper()
    if sym in _PRICE_CACHE:
        return _PRICE_CACHE[sym]
    price = None
    try:
        ticker = _public_client().client.futures_symbol_ticker(symbol=sym)
        price = float(ticker["price"])
    except Exception as exc:
        logger.debug("Live price unavailable for %s: %s", bot.symbol, exc)
    if price is None:
        last = (
            SignalLog.objects.filter(bot_config=bot)
            .exclude(price__isnull=True)
            .order_by("-timestamp")
            .values_list("price", flat=True)
            .first()
        )
        if last is not None:
            price = float(last)
    if price is not None:
        _PRICE_CACHE[sym] = float(price)
    return float(price) if price is not None else None


def _strategy_scope(marker: str) -> Q:
    """Group by the strategy label written into every live trade note."""
    return Q(notes__contains=marker)


def _open_rows(marker: str) -> List[Dict[str, Any]]:
    rows = []
    trades = (
        Trade.objects.filter(_strategy_scope(marker), status="OPEN")
        .select_related("bot_config", "bot_config__account")
        .order_by("entry_time")
    )
    for trade in trades:
        entry = float(trade.entry_price or 0)
        qty = float(trade.quantity or 0)
        price = _current_price(trade.bot_config)
        if not price:
            price = entry
        if trade.side == "SHORT":
            pnl = (entry - price) * qty
            pct = ((entry - price) / entry * 100.0) if entry else 0.0
        else:
            pnl = (price - entry) * qty
            pct = ((price - entry) / entry * 100.0) if entry else 0.0
        rows.append(
            {
                "symbol": trade.bot_config.symbol,
                "interval": trade.bot_config.interval,
                "account": trade.bot_config.account.name if trade.bot_config.account_id else "—",
                "side": trade.side,
                "entry_time": trade.entry_time,
                "entry_price": entry,
                "current_price": price,
                "quantity": qty,
                "unrealized_pnl": round(pnl, 2),
                "unrealized_pct": round(pct, 2),
                "grade": grade_for_pct(pct),
                "duration": _duration(trade.entry_time),
                "entry_reason": _entry_reason(trade),
                "stop_price": float(trade.stop_price) if trade.stop_price is not None else None,
                "target_price": float(trade.target_price) if trade.target_price is not None else None,
            }
        )
    return rows


def _stats(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    pnls = [r["pnl"] for r in rows]
    pcts = [r["pnl_pct"] for r in rows if r["pnl_pct"] is not None]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    grades = {g: 0 for g in GRADE_ORDER}
    for row in rows:
        if row["grade"] in grades:
            grades[row["grade"]] += 1
    return {
        "count": len(rows),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(rows) * 100.0, 1) if rows else 0.0,
        "net_pnl": round(sum(pnls), 2),
        "avg_pct": round(sum(pcts) / len(pcts), 3) if pcts else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else (999.0 if gross_win else 0.0),
        "grades": grades,
    }


def _closed_rows(marker: str, start) -> List[Dict[str, Any]]:
    rows = []
    trades = (
        Trade.objects.filter(
            _strategy_scope(marker),
            status="CLOSED",
            exit_time__gte=start,
            pnl__isnull=False,
        )
        .select_related("bot_config", "bot_config__account")
        .order_by("exit_time")
    )
    for trade in trades:
        pnl = float(trade.pnl or 0)
        pct = _pct(trade.pnl_pct)
        rows.append(
            {
                "symbol": trade.bot_config.symbol,
                "interval": trade.bot_config.interval,
                "account": trade.bot_config.account.name if trade.bot_config.account_id else "—",
                "side": trade.side,
                "entry_time": trade.entry_time,
                "exit_time": trade.exit_time,
                "entry_price": float(trade.entry_price or 0),
                "exit_price": float(trade.exit_price) if trade.exit_price is not None else None,
                "pnl": round(pnl, 2),
                "pnl_pct": pct,
                "grade": grade_for_pct(pct),
                "duration": _duration(trade.entry_time, trade.exit_time),
                "entry_reason": _entry_reason(trade),
                "exit_reason": _exit_reason(trade),
            }
        )
    return rows


def collect_snapshot(window_hours: int = 3, context_days: int = 7) -> Dict[str, Any]:
    """Build the per-strategy snapshot used for the email and the AI prompt."""
    now = timezone.now()
    window_start = now - timedelta(hours=window_hours)
    context_start = now - timedelta(days=context_days)
    snapshot = {
        "generated_at": now,
        "window_hours": window_hours,
        "context_days": context_days,
        "strategies": [],
    }
    for key, label, _slug, marker in STRATEGY_DEFS:
        open_rows = _open_rows(marker)
        closed_rows = _closed_rows(marker, window_start)
        context_rows = _closed_rows(marker, context_start)
        snapshot["strategies"].append(
            {
                "key": key,
                "label": label,
                "open": open_rows,
                "closed": closed_rows,
                "closed_stats": _stats(closed_rows),
                "recent": context_rows[-40:],
                "recent_stats": _stats(context_rows),
            }
        )
    return snapshot


def _fmt_money(value: Optional[float]) -> str:
    if value is None:
        return "–"
    return f"${value:,.2f}"


def _build_ai_prompt(snapshot: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append("You are a senior quantitative trading coach and risk manager.")
    lines.append(
        "Analyse the three live strategies below. Grade context: A >= +2%, B >= +1%, "
        "C > 0%, D <= 0% (realized for closed trades, unrealized for open trades)."
    )
    lines.append(
        "For each strategy, do a forward-looking review: identify the trades that were entered or "
        "exited poorly and describe what a better trade would have looked like (counterfactual). "
        "Then propose modest parameter changes that would have improved the RECENT trades, using "
        "only the allowed keys for that strategy. If the same structural entry/exit mistake keeps "
        "repeating and parameters alone cannot fix it, set logic_change_needed=true and explain "
        "the required logic change in logic_reason; otherwise set it false. "
        "C and D graded trades are the primary review candidates: focus on the "
        "patterns behind them and target A/B outcomes."
    )
    lines.append(
        "Allowed keys: stddev = deviation_factor, chunk_size, rolling, min_degree, use_slope, "
        "slope_lookback, entry_vwap_window, exit_vwap_window, entry_confirm_bars, exit_confirm_bars, "
        "exit_body_multiplier, stop_loss_sigma, profit_arm_sigma, profit_giveback_sigma, "
        "slope_decay_deg, exit_trend_gate. "
        "renko = brick_multiplier, entry_bricks, exit_bricks, htf_vwap_window, entry_vwap_window, "
        "stop_loss_bricks, profit_arm_bricks, profit_giveback_bricks, breakeven_wait_min, "
        "breakeven_min_bricks, max_entry_dist_bricks. "
        "multi_timeframe = sl_atr_mult, trail_atr_mult, trail_arm_r, breakeven_r, tp_r, "
        "max_hold_bars, rsi_long_high, rsi_short_low, adx_min_entry, adx_max_entry."
    )
    lines.append(
        "Return JSON ONLY with one entry per strategy key and this shape:\n"
        '{"stddev":{"diagnosis":"2-4 sentences","mistakes":["..."],"improvements":["..."],'
        '"counterfactual":"what a better recent trade would have looked like",'
        '"suggested_changes":{"param": value},'
        '"logic_change_needed":false,'
        '"logic_reason":"why the entry/exit logic itself needs to change (or empty)"},'
        '"renko":{...},"multi_timeframe":{...}}'
    )
    lines.append(
        "Be specific and evidence-based. Focus on entry timing, exit quality, stop placement, "
        "trade filtering and risk sizing. Do not invent trades or numbers."
    )
    lines.append("")
    for strat in snapshot["strategies"]:
        lines.append(f"=== {strat['label']} ({strat['key']}) ===")
        stats = strat["recent_stats"]
        lines.append(
            f"Last {snapshot['context_days']} days: {stats['count']} closed, "
            f"win_rate {stats['win_rate']}%, net {_fmt_money(stats['net_pnl'])}, "
            f"PF {stats['profit_factor']}, avg {stats['avg_pct']:+.3f}%, grades {stats['grades']}"
        )
        lines.append(f"Open positions: {len(strat['open'])}")
        for row in strat["open"]:
            lines.append(
                f"  OPEN {row['symbol']} {row['side']} @ {_fmt_money(row['entry_price'])} "
                f"-> now {_fmt_money(row['current_price'])} | unrealized {row['unrealized_pct']:+.2f}% "
                f"| grade {row['grade']} | held {row['duration']} | opened: {row['entry_reason']}"
            )
        lines.append(f"Closed in last {snapshot['window_hours']}h: {len(strat['closed'])}")
        for row in strat["closed"]:
            lines.append(
                f"  CLOSED {row['symbol']} {row['side']} {_fmt_money(row['entry_price'])} -> "
                f"{_fmt_money(row['exit_price'])} | {row['pnl_pct']:+.2f}% {_fmt_money(row['pnl'])} "
                f"| grade {row['grade']} | held {row['duration']} | entry: {row['entry_reason']} "
                f"| exit: {row['exit_reason']}"
            )
        lines.append(f"Recent closed sample ({len(strat['recent'])}):")
        for row in strat["recent"]:
            lines.append(
                f"  {row['exit_time']:%Y-%m-%d %H:%M} {row['symbol']} {row['side']} "
                f"{row['pnl_pct']:+.2f}% grade {row['grade']} | exit: {row['exit_reason'][:160]}"
            )
        lines.append("")
    return "\n".join(lines)


def _parse_ai_json(text: str) -> Dict[str, Any]:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def analyze_with_ai(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Ask Gemini for per-strategy improvements. Returns {analysis|error, model}."""
    try:
        from trading.services.ai_coach import _call_gemini

        text, model = _call_gemini([{"text": _build_ai_prompt(snapshot)}])
        data = _parse_ai_json(text)
        if not data:
            return {"error": "AI returned an unparseable response.", "model": model, "analysis": {}}
        return {"error": None, "model": model, "analysis": data}
    except Exception as exc:
        logger.warning("Strategy report AI analysis failed: %s", exc)
        return {"error": str(exc), "model": None, "analysis": {}}


_HISTORY_CACHE: Dict[tuple, Any] = {}


def _history(symbol: str, interval: str, limit: int = 12000):
    """Fetch and cache history for holdout validation (one fetch per symbol/interval)."""
    key = (symbol.upper(), interval)
    if key not in _HISTORY_CACHE:
        client = _public_client()
        _HISTORY_CACHE[key] = client.fetch_klines_history(symbol, interval, limit=limit)
    return _HISTORY_CACHE[key]


def _run_strategy(key: str, df, bot: BotConfig, params: Dict[str, Any]) -> Dict[str, Any]:
    from trading.services.strategy_runtime import run_backtest

    fee = float(bot.fee_pct or 0.0005)
    return run_backtest(key, df, bot.symbol, params, 1.0, fee)


def apply_improvements(snapshot: Dict[str, Any], ai: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Validate AI parameter changes on a holdout and apply the winners.

    The last 10,000 candles are treated as out-of-sample. A change is applied to a
    bot only when the holdout net PnL improves without a materially worse win
    rate or drawdown. Every applied change is written to AIAnalysisLog.
    """
    from trading.services.ai_coach import sanitize_param_suggestions
    from trading.services.ai_optimizer import _apply_params

    analysis = ai.get("analysis") or {}
    model = ai.get("model") or ""
    applied: List[Dict[str, Any]] = []
    for strat in snapshot["strategies"]:
        key = strat["key"]
        row = analysis.get(key) or {}
        raw_changes = row.get("suggested_changes") or {}
        if not isinstance(raw_changes, dict) or not raw_changes:
            continue
        bots = BotConfig.objects.filter(strategy_type=key, is_active=True).order_by("id")
        for bot in bots:
            changes = sanitize_param_suggestions(bot, raw_changes)
            current = dict(bot.strategy_params or {})
            changes = {k: v for k, v in changes.items() if current.get(k) != v}
            if not changes:
                continue
            try:
                df = _history(bot.symbol, bot.interval)
            except Exception as exc:
                logger.debug("History unavailable for %s: %s", bot.symbol, exc)
                continue
            holdout = df.tail(10000)
            if len(holdout) < 300:
                continue
            try:
                before = _summary(_run_strategy(key, holdout, bot, current))
                after = _summary(_run_strategy(key, holdout, bot, {**current, **changes}))
            except Exception as exc:
                logger.warning("Holdout validation failed for %s: %s", bot.symbol, exc)
                continue
            if before["trades"] < 3 or after["trades"] < 3:
                continue
            improved = (
                after["net"] >= 1.0
                and after["net"] > before["net"]
                and after["win_rate"] >= before["win_rate"] - 2.0
                and after["drawdown"] <= max(before["drawdown"] * 1.5, 1.0)
                and after["ab_ratio"] >= before["ab_ratio"]
                and after["d_ratio"] <= before["d_ratio"]
            )
            if not improved:
                continue
            try:
                _apply_params(bot, changes, {}, [])
            except Exception as exc:
                logger.warning("Could not apply AI params to %s: %s", bot.symbol, exc)
                continue
            try:
                AIAnalysisLog.objects.create(
                    bot_config=bot,
                    symbol=bot.symbol,
                    interval=bot.interval,
                    strategy_type=key,
                    params=dict(bot.strategy_params or {}),
                    suggestions=changes,
                    additions={},
                    removals=[],
                    diagnosis=row.get("diagnosis") or "",
                    mistakes=row.get("mistakes") or [],
                    exit_analysis=row.get("counterfactual") or row.get("exit_analysis") or "",
                    expected_effect=row.get("expected_effect") or "",
                    model=model,
                    before_summary=before,
                    after_summary=after,
                    improved=True,
                    validated_tested=len(holdout),
                )
            except Exception as exc:
                logger.warning("Could not store AI improvement log for %s: %s", bot.symbol, exc)
            applied.append(
                {
                    "strategy": key,
                    "symbol": bot.symbol,
                    "changes": changes,
                    "old_params": {k: current.get(k) for k in changes},
                    "before": before,
                    "after": after,
                    "reason": row.get("counterfactual") or row.get("diagnosis") or "",
                }
            )
    return applied


def _grade_class(grade: str) -> str:
    return {
        "A": "background:#052e16;color:#4ade80;border:1px solid #16a34a",
        "B": "background:#082f49;color:#38bdf8;border:1px solid #0284c7",
        "C": "background:#451a03;color:#fbbf24;border:1px solid #d97706",
        "D": "background:#450a0a;color:#f87171;border:1px solid #dc2626",
    }.get(grade, "background:#1e293b;color:#94a3b8;border:1px solid #334155")


def _grade_badge(grade: str) -> str:
    return (
        f'<span style="display:inline-block;padding:1px 7px;border-radius:999px;'
        f'font-size:11px;font-weight:700;{_grade_class(grade)}">{escape(grade)}</span>'
    )


def public_summary(text: Any, limit: int = 320) -> str:
    """Strip code fences/snippets so the email only contains plain-English developments."""
    raw = str(text or "")
    raw = re.sub(r"```.*?```", "", raw, flags=re.S)
    kept = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(("def ", "class ", "import ", "from ", "return ", "async def ")):
            continue
        if "`" in stripped:
            stripped = stripped.replace("`", "")
        kept.append(stripped)
    summary = re.sub(r"\s+", " ", " ".join(kept)).strip()
    return summary[:limit]


def render_text(snapshot: Dict[str, Any], ai: Dict[str, Any], improvements: Optional[List[Dict[str, Any]]] = None, logic_changes: Optional[List[Dict[str, Any]]] = None) -> str:
    improvements = improvements or []
    logic_changes = logic_changes or []
    lines = [
        "QuantBots.co — 3-Hour Strategy Report",
        f"Generated: {snapshot['generated_at']:%Y-%m-%d %H:%M} UTC",
        f"Closed-trade window: last {snapshot['window_hours']} hours",
        "",
    ]
    analysis = ai.get("analysis") or {}
    if ai.get("error"):
        lines.append(f"AI analysis unavailable: {ai['error']}")
        lines.append("")
    for strat in snapshot["strategies"]:
        lines.append(f"=== {strat['label']} ===")
        rs = strat["recent_stats"]
        lines.append(
            f"Recent form ({snapshot['context_days']}d): {rs['count']} closed, "
            f"{rs['win_rate']}% win, net {_fmt_money(rs['net_pnl'])}, PF {rs['profit_factor']}, "
            f"grades {rs['grades']}"
        )
        if strat["open"]:
            lines.append(f"Open positions ({len(strat['open'])}):")
            for row in strat["open"]:
                lines.append(
                    f"  [{row['grade']}] {row['symbol']} {row['side']} @ {_fmt_money(row['entry_price'])} "
                    f"now {_fmt_money(row['current_price'])} | {row['unrealized_pct']:+.2f}% "
                    f"({_fmt_money(row['unrealized_pnl'])}) | held {row['duration']}"
                )
                lines.append(f"      opened: {row['entry_reason']}")
        else:
            lines.append("Open positions: none")
        cs = strat["closed_stats"]
        lines.append(
            f"Closed in window: {cs['count']} | {cs['wins']}W/{cs['losses']}L | "
            f"win {cs['win_rate']}% | net {_fmt_money(cs['net_pnl'])} | grades {cs['grades']}"
        )
        for row in strat["closed"]:
            lines.append(
                f"  [{row['grade']}] {row['symbol']} {row['side']} "
                f"{_fmt_money(row['entry_price'])} -> {_fmt_money(row['exit_price'])} | "
                f"{row['pnl_pct']:+.2f}% {_fmt_money(row['pnl'])} | held {row['duration']}"
            )
            lines.append(f"      exit: {row['exit_reason']}")
        ai_row = analysis.get(strat["key"]) or {}
        if ai_row:
            lines.append("AI review:")
            if ai_row.get("diagnosis"):
                lines.append(f"  Diagnosis: {public_summary(ai_row['diagnosis'])}")
            if ai_row.get("counterfactual"):
                lines.append(f"  Better trade: {public_summary(ai_row['counterfactual'])}")
            for item in ai_row.get("mistakes") or []:
                lines.append(f"  - Mistake: {public_summary(item)}")
            for item in ai_row.get("improvements") or []:
                lines.append(f"  + Improve: {public_summary(item)}")
        applied_here = [x for x in improvements if x["strategy"] == strat["key"]]
        if applied_here:
            lines.append("AI improvements applied (holdout-validated):")
            for imp in applied_here:
                changes = ", ".join(f"{k} {imp.get('old_params', {}).get(k, '?')}->{v}" for k, v in imp["changes"].items())
                lines.append(
                    f"  {imp['symbol']}: {changes} | net ${imp['before']['net']:+.2f} -> "
                    f"${imp['after']['net']:+.2f} | win {imp['before']['win_rate']:.1f}% -> "
                    f"{imp['after']['win_rate']:.1f}% | A/B {imp['before'].get('ab_ratio', 0):.1f}% -> "
                    f"{imp['after'].get('ab_ratio', 0):.1f}% | D {imp['before'].get('d_ratio', 0):.1f}% -> "
                    f"{imp['after'].get('d_ratio', 0):.1f}%"
                )
        else:
            lines.append("AI improvements applied: none validated this cycle")
        logic_here = [x for x in logic_changes if x["strategy"] == strat["key"]]
        applied_logic = [x for x in logic_here if x.get("applied", True)]
        rejected_logic = [x for x in logic_here if not x.get("applied", True)]
        if applied_logic:
            lines.append("AI logic improvements applied (holdout-validated):")
            for ch in applied_logic:
                lines.append(
                    f"  New development v{ch['version']}: {public_summary(ch['reason'])} | "
                    f"holdout net ${ch['before']['net']:+.2f} -> ${ch['after']['net']:+.2f} | "
                    f"win {ch['before']['win_rate']:.1f}% -> {ch['after']['win_rate']:.1f}% | "
                    f"A/B {ch['before'].get('ab_ratio', 0):.1f}% -> {ch['after'].get('ab_ratio', 0):.1f}% | "
                    f"D {ch['before'].get('d_ratio', 0):.1f}% -> {ch['after'].get('d_ratio', 0):.1f}%"
                )
        if rejected_logic:
            for ch in rejected_logic:
                after_txt = (
                    f" | net ${ch['before']['net']:+.2f} -> ${ch['after']['net']:+.2f}"
                    if ch.get("after")
                    else ""
                )
                lines.append(f"AI logic proposal rejected after holdout validation: {public_summary(ch['reason'])}{after_txt}")
        if not logic_here:
            lines.append("AI logic improvements: no validated change this cycle")
        lines.append("")
    return "\n".join(lines)


def render_html(snapshot: Dict[str, Any], ai: Dict[str, Any], improvements: Optional[List[Dict[str, Any]]] = None, logic_changes: Optional[List[Dict[str, Any]]] = None) -> str:
    analysis = ai.get("analysis") or {}
    improvements = improvements or []
    logic_changes = logic_changes or []
    parts = [
        '<div style="font-family:Roboto,Arial,sans-serif;background:#0a0e14;color:#e2e8f0;'
        'padding:24px;max-width:920px;margin:0 auto">',
        '<div style="border-bottom:1px solid #30363d;padding-bottom:14px;margin-bottom:20px">'
        '<div style="font-size:22px;font-weight:900;color:#fff">QuantBots.co — '
        '<span style="color:#f97316">3-Hour Strategy Report</span></div>'
        f'<div style="font-size:12px;color:#94a3b8;margin-top:4px">Generated '
        f'{snapshot["generated_at"]:%Y-%m-%d %H:%M} UTC · closed window '
        f'{snapshot["window_hours"]}h</div></div>',
    ]
    if ai.get("error"):
        parts.append(
            f'<div style="padding:10px 12px;border:1px solid #7f1d1d;background:#450a0a;'
            f'color:#fca5a5;border-radius:8px;font-size:12px;margin-bottom:16px">'
            f"AI analysis unavailable: {escape(str(ai['error']))}</div>"
        )
    for strat in snapshot["strategies"]:
        rs = strat["recent_stats"]
        parts.append(
            '<div style="border:1px solid #30363d;background:#0d1117;border-radius:12px;'
            'margin-bottom:18px;overflow:hidden">'
        )
        parts.append(
            '<div style="padding:14px 16px;border-bottom:1px solid #30363d">'
            f'<div style="font-size:16px;font-weight:800;color:#fff">{escape(strat["label"])}</div>'
            f'<div style="font-size:11px;color:#94a3b8;margin-top:3px">Last '
            f'{snapshot["context_days"]}d: {rs["count"]} closed · {rs["win_rate"]}% win · '
            f'net {_fmt_money(rs["net_pnl"])} · PF {rs["profit_factor"]}</div></div>'
        )
        # Open positions
        parts.append('<div style="padding:12px 16px"><div style="font-size:12px;font-weight:700;'
                     'color:#fb923c;text-transform:uppercase;letter-spacing:.08em;margin-bottom:8px">'
                     f'Open positions ({len(strat["open"])})</div>')
        if strat["open"]:
            parts.append('<table style="width:100%;border-collapse:collapse;font-size:12px">')
            parts.append(
                '<tr style="color:#94a3b8;text-align:left"><th style="padding:4px">Grade</th>'
                '<th style="padding:4px">Symbol</th><th style="padding:4px">Side</th>'
                '<th style="padding:4px">Entry</th><th style="padding:4px">Now</th>'
                '<th style="padding:4px">Unrealized</th><th style="padding:4px">Held</th></tr>'
            )
            for row in strat["open"]:
                color = "#4ade80" if row["unrealized_pnl"] >= 0 else "#f87171"
                parts.append(
                    f'<tr style="border-top:1px solid #1e293b"><td style="padding:5px">'
                    f'{_grade_badge(row["grade"])}</td>'
                    f'<td style="padding:5px;color:#fff">{escape(row["symbol"])}</td>'
                    f'<td style="padding:5px">{escape(row["side"])}</td>'
                    f'<td style="padding:5px">{_fmt_money(row["entry_price"])}</td>'
                    f'<td style="padding:5px">{_fmt_money(row["current_price"])}</td>'
                    f'<td style="padding:5px;color:{color}">{row["unrealized_pct"]:+.2f}% '
                    f'({_fmt_money(row["unrealized_pnl"])})</td>'
                    f'<td style="padding:5px;color:#94a3b8">{escape(row["duration"])}</td></tr>'
                    f'<tr><td colspan="7" style="padding:0 5px 8px 5px;color:#64748b;font-size:11px">'
                    f'Opened: {escape(row["entry_reason"])}</td></tr>'
                )
            parts.append("</table>")
        else:
            parts.append('<div style="font-size:12px;color:#64748b">None</div>')
        parts.append("</div>")
        # Closed
        cs = strat["closed_stats"]
        parts.append(
            '<div style="padding:12px 16px;border-top:1px solid #1e293b">'
            '<div style="font-size:12px;font-weight:700;color:#fb923c;text-transform:uppercase;'
            'letter-spacing:.08em;margin-bottom:8px">'
            f'Closed in last {snapshot["window_hours"]}h ({cs["count"]}) — '
            f'{cs["wins"]}W/{cs["losses"]}L · {cs["win_rate"]}% · net {_fmt_money(cs["net_pnl"])}'
            "</div>"
        )
        if strat["closed"]:
            parts.append('<table style="width:100%;border-collapse:collapse;font-size:12px">')
            parts.append(
                '<tr style="color:#94a3b8;text-align:left"><th style="padding:4px">Grade</th>'
                '<th style="padding:4px">Symbol</th><th style="padding:4px">Side</th>'
                '<th style="padding:4px">Entry → Exit</th><th style="padding:4px">PnL</th>'
                '<th style="padding:4px">Held</th></tr>'
            )
            for row in strat["closed"]:
                color = "#4ade80" if row["pnl"] >= 0 else "#f87171"
                parts.append(
                    f'<tr style="border-top:1px solid #1e293b"><td style="padding:5px">'
                    f'{_grade_badge(row["grade"])}</td>'
                    f'<td style="padding:5px;color:#fff">{escape(row["symbol"])}</td>'
                    f'<td style="padding:5px">{escape(row["side"])}</td>'
                    f'<td style="padding:5px">{_fmt_money(row["entry_price"])} → '
                    f'{_fmt_money(row["exit_price"])}</td>'
                    f'<td style="padding:5px;color:{color}">{row["pnl_pct"]:+.2f}% '
                    f'({_fmt_money(row["pnl"])})</td>'
                    f'<td style="padding:5px;color:#94a3b8">{escape(row["duration"])}</td></tr>'
                    f'<tr><td colspan="6" style="padding:0 5px 8px 5px;color:#64748b;font-size:11px">'
                    f'Exit: {escape(row["exit_reason"])}</td></tr>'
                )
            parts.append("</table>")
        else:
            parts.append('<div style="font-size:12px;color:#64748b">No closed trades.</div>')
        parts.append("</div>")
        # AI analysis
        ai_row = analysis.get(strat["key"]) or {}
        if ai_row:
            parts.append(
                '<div style="padding:12px 16px;border-top:1px solid #1e293b;background:#090d13">'
                '<div style="font-size:12px;font-weight:700;color:#a78bfa;text-transform:uppercase;'
                'letter-spacing:.08em;margin-bottom:6px">AI review</div>'
            )
            if ai_row.get("diagnosis"):
                parts.append(
                    f'<div style="font-size:12px;color:#cbd5e1;line-height:1.6;margin-bottom:8px">'
                    f'{escape(public_summary(ai_row["diagnosis"]))}</div>'
                )
            if ai_row.get("counterfactual"):
                parts.append(
                    f'<div style="font-size:12px;color:#cbd5e1;line-height:1.6;margin-bottom:6px">'
                    f'<span style="color:#94a3b8;font-weight:700">Better trade:</span> '
                    f'{escape(public_summary(ai_row["counterfactual"]))}</div>'
                )
            for label, key in (("Mistakes", "mistakes"), ("Improvements", "improvements")):
                items = ai_row.get(key) or []
                if items:
                    parts.append(
                        f'<div style="font-size:11px;font-weight:700;color:#94a3b8;'
                        f'text-transform:uppercase;letter-spacing:.06em;margin:6px 0 3px">{label}</div>'
                    )
                    parts.append('<ul style="margin:0 0 4px 18px;padding:0;font-size:12px;color:#cbd5e1">')
                    for item in items:
                        parts.append(f"<li style='margin:2px 0'>{escape(public_summary(item))}</li>")
                    parts.append("</ul>")
            parts.append("</div>")
        applied_here = [x for x in improvements if x["strategy"] == strat["key"]]
        parts.append(
            '<div style="padding:12px 16px;border-top:1px solid #1e293b">'
            '<div style="font-size:12px;font-weight:700;color:#34d399;text-transform:uppercase;'
            'letter-spacing:.08em;margin-bottom:6px">AI improvements applied</div>'
        )
        if applied_here:
            parts.append('<table style="width:100%;border-collapse:collapse;font-size:12px">')
            for imp in applied_here:
                changes = escape(", ".join(f"{k} {imp.get('old_params', {}).get(k, '?')}->{v}" for k, v in imp["changes"].items()))
                parts.append(
                    f'<tr><td style="padding:4px;color:#fff">{escape(imp["symbol"])}</td>'
                    f'<td style="padding:4px;color:#cbd5e1">{changes}</td>'
                    f'<td style="padding:4px;color:#4ade80">net ${imp["before"]["net"]:+.2f} → '
                    f'${imp["after"]["net"]:+.2f}</td>'
                    f'<td style="padding:4px;color:#94a3b8">win {imp["before"]["win_rate"]:.1f}% → '
                    f'{imp["after"]["win_rate"]:.1f}% · A/B {imp["before"].get("ab_ratio", 0):.1f}% → '
                    f'{imp["after"].get("ab_ratio", 0):.1f}% · D {imp["before"].get("d_ratio", 0):.1f}% → '
                    f'{imp["after"].get("d_ratio", 0):.1f}%</td></tr>'
                )
            parts.append("</table>")
        else:
            parts.append('<div style="font-size:12px;color:#64748b">No validated parameter change this cycle.</div>')
        parts.append("</div>")
        logic_here = [x for x in logic_changes if x["strategy"] == strat["key"]]
        applied_logic = [x for x in logic_here if x.get("applied", True)]
        rejected_logic = [x for x in logic_here if not x.get("applied", True)]
        parts.append(
            '<div style="padding:12px 16px;border-top:1px solid #1e293b">'
            '<div style="font-size:12px;font-weight:700;color:#38bdf8;text-transform:uppercase;'
            'letter-spacing:.08em;margin-bottom:6px">AI logic improvements</div>'
        )
        if applied_logic:
            for ch in applied_logic:
                parts.append(
                    f'<div style="font-size:12px;color:#cbd5e1;margin-bottom:5px">'
                    f'<span style="color:#38bdf8;font-weight:700">New development v{ch["version"]}</span> '
                    f'{escape(public_summary(ch["reason"]))}<br>'
                    f'<span style="color:#94a3b8">holdout net ${ch["before"]["net"]:+.2f} → '
                    f'${ch["after"]["net"]:+.2f} · win {ch["before"]["win_rate"]:.1f}% → '
                    f'{ch["after"]["win_rate"]:.1f}% · A/B {ch["before"].get("ab_ratio", 0):.1f}% → '
                    f'{ch["after"].get("ab_ratio", 0):.1f}% · D {ch["before"].get("d_ratio", 0):.1f}% → '
                    f'{ch["after"].get("d_ratio", 0):.1f}%</span></div>'
                )
        if rejected_logic:
            for ch in rejected_logic:
                after_txt = (
                    f' · net ${ch["before"]["net"]:+.2f} → ${ch["after"]["net"]:+.2f}'
                    if ch.get("after")
                    else ""
                )
                parts.append(
                    f'<div style="font-size:12px;color:#fbbf24;margin-bottom:5px">Proposal rejected: '
                    f'{escape(public_summary(ch["reason"]))}<span style="color:#94a3b8">{after_txt}</span></div>'
                )
        if not logic_here:
            parts.append('<div style="font-size:12px;color:#64748b">No validated logic change this cycle.</div>')
        parts.append("</div>")
        parts.append("</div>")
    parts.append(
        '<div style="font-size:10px;color:#475569;text-align:center;margin-top:14px">'
        "Generated automatically by QuantBots.co · grades: A ≥ +2%, B ≥ +1%, C &gt; 0%, D ≤ 0%"
        "</div></div>"
    )
    return "".join(parts)


def build_and_send_report() -> Dict[str, Any]:
    recipients = list(getattr(settings, "STRATEGY_REPORT_RECIPIENTS", []) or [])
    if not recipients or not getattr(settings, "EMAIL_HOST", ""):
        return {"sent": False, "reason": "email is not configured"}
    snapshot = collect_snapshot()
    ai = analyze_with_ai(snapshot)
    improvements = apply_improvements(snapshot, ai)
    from trading.services.strategy_codegen import evolve_logic

    logic_changes = evolve_logic(snapshot, ai)
    subject = f"QuantBots 3-hour strategy report — {snapshot['generated_at']:%Y-%m-%d %H:%M} UTC"
    text_body = render_text(snapshot, ai, improvements, logic_changes)
    html_body = render_html(snapshot, ai, improvements, logic_changes)
    message = EmailMultiAlternatives(
        subject,
        text_body,
        getattr(settings, "DEFAULT_FROM_EMAIL", None),
        recipients,
    )
    message.attach_alternative(html_body, "text/html")
    sent = message.send()
    logger.info("Strategy report sent to %s (message count=%s)", recipients, sent)
    return {
        "sent": bool(sent),
        "recipients": recipients,
        "strategies": [s["key"] for s in snapshot["strategies"]],
        "ai_model": ai.get("model"),
        "ai_error": ai.get("error"),
        "improvements": len(improvements),
        "logic_changes": len(logic_changes),
    }
