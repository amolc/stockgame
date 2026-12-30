"""Fully automated AI logic evolution for the three live strategies.

The AI writes a replacement Python module implementing the same interface as the
core strategy services. Candidates run in a subprocess on a 10,000-candle
holdout; only modules that improve net PnL, keep a positive result, do not lose
more than 2 win-rate points and keep drawdown controlled are activated.
"""

from __future__ import annotations

import json
import logging
import os
import pickle
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from django.conf import settings

from trading.services.strategy_runtime import (
    GENERATED_DIR,
    _summary,
    activate,
    run_backtest,
)

logger = logging.getLogger(__name__)

_LAST_CANDIDATE_ERROR = ""


STRATEGY_DESCRIPTIONS = {
    "stddev": (
        "Ai Standard Deviation Regression: VWAP-anchored linear regression channel. "
        "Long entries on a confirmed close above the rolling entry VWAP in a positive "
        "slope/channel; short entries mirror it. Exits use an exit VWAP cross, slope "
        "trend gates, a profit guard and a wide sigma stop. Heikin-Ashi is used for "
        "indicators, real OHLC for fills."
    ),
    "renko": (
        "Ai Renko + HTF VWAP: causal Renko bricks sized from median true range. Enter on "
        "a brick flip or HTF VWAP cross aligned with the brick direction; exit on a "
        "brick flip, a hard brick stop, profit lock, or HTF VWAP gate."
    ),
    "multi_timeframe": (
        "Ai Multi-Timeframe Trend: regime router over several ideas (trend continuation, "
        "Bollinger reversion, squeeze breakout, VWAP reversion, MACD momentum, "
        "Donchian breakout, Stoch-RSI reversal). Entries are gated by ADX/RSI/HTF; "
        "exits use ATR stops, a trailing stop armed after +1R, breakeven, an optional "
        "R-target and a max holding period."
    ),
}

MODULE_TEMPLATE = '''"""AI-generated strategy logic. Replace this module as a whole."""

import numpy as np
import pandas as pd


def evaluate_latest_signal(df, **kwargs):
    """Return a signal dict for the latest closed candle.

    Required keys: signal ("BUY"/"SELL"/"BUYCLOSE"/"SELLCLOSE"/"NONE"),
    reason, timestamp, price, active_price, fast_ema, slow_ema,
    target_distance, stop_distance, details.
    """
    raise NotImplementedError


def run_backtest(df, symbol="", qty=1.0, fee_pct=0.0005, **params):
    """Return {"summary": {...}, "recent_trades": [...], "recent_signals": [...]}.

    summary must include total_trades, open_trades, wins, losses, win_rate,
    net_pnl, max_drawdown, signals_generated, qty.
    """
    raise NotImplementedError
'''


CORE_SOURCE_PATHS = {
    "stddev": "trading/services/std_dev_strategy_service.py",
    "renko": "trading/services/renko_strategy_service.py",
    "multi_timeframe": "trading/services/multi_timeframe_strategy_service.py",
}


def _core_source(key: str) -> str:
    path = Path(settings.BASE_DIR) / CORE_SOURCE_PATHS[key]
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return ""
    if key == "stddev":
        blocks = []
        for start_marker, end_marker in (
            ("def _step_reversal_exit", "def _flip_if_confirmed"),
            ("def evaluate_latest_signal", "def run_backtest"),
        ):
            a = text.find(start_marker)
            b = text.find(end_marker, a + 1) if a >= 0 else -1
            if a >= 0:
                blocks.append(text[a : b if b > a else a + 24000])
        return "\n\n".join(blocks)
    if len(text) > 45000:
        return text[:45000]
    return text


def _strategy_context(snapshot: Dict[str, Any], key: str) -> str:
    strat = next((s for s in snapshot["strategies"] if s["key"] == key), None)
    if strat is None:
        return ""
    lines = []
    rs = strat["recent_stats"]
    lines.append(
        f"7-day form: {rs['count']} closed, win {rs['win_rate']}%, net {rs['net_pnl']}, "
        f"PF {rs['profit_factor']}, grades {rs['grades']}"
    )
    for row in strat["open"]:
        lines.append(
            f"OPEN {row['symbol']} {row['side']} {row['unrealized_pct']:+.2f}% grade {row['grade']} "
            f"opened: {row['entry_reason']}"
        )
    for row in strat["closed"]:
        lines.append(
            f"CLOSED {row['symbol']} {row['side']} {row['pnl_pct']:+.2f}% grade {row['grade']} "
            f"exit: {row['exit_reason']}"
        )
    for row in strat["recent"][-12:]:
        lines.append(f"RECENT {row['symbol']} {row['side']} {row['pnl_pct']:+.2f}% grade {row['grade']}")
    return "\n".join(lines)


def _build_prompt(key: str, snapshot: Dict[str, Any], ai_row: Dict[str, Any], feedback: str = "") -> str:
    feedback_block = f"\nPrevious attempt feedback (fix this): {feedback}\n" if feedback else ""
    return f"""You are a senior quantitative developer. Write a complete replacement Python module
for the live strategy below. This runs automatically after validation, so be careful.

Strategy key: {key}
Logic: {STRATEGY_DESCRIPTIONS.get(key, key)}
AI diagnosis: {ai_row.get('diagnosis', '')}
Better-trade counterfactual: {ai_row.get('counterfactual', '')}
{feedback_block}
Report context:
{_strategy_context(snapshot, key)}

Current core implementation (use this as the base and make the smallest coherent change;
keep everything else unchanged):
{_core_source(key)}

Interface (must implement both functions exactly):
{MODULE_TEMPLATE}

Rules:
- Use only numpy, pandas and these repo helpers if useful:
  from trading.services.heikin_ashi import to_heikin_ashi
- No network, filesystem, os, sys, subprocess, eval, exec, importlib or Django ORM.
- evaluate_latest_signal must evaluate the latest CLOSED candle and return the keys above.
- run_backtest must simulate with fees on real OHLC and return the summary/trades shape above.
- Make the SMALLEST targeted change to the current implementation. Do not rewrite the strategy.
- C and D graded trades are the review candidates. Target the patterns behind them and increase A/B outcomes.
- The change must improve net, increase the A/B ratio and reduce the D ratio versus the current logic.
- Keep the new logic coherent with the strategy concept; do not simply hard-code trades.
- Do NOT abstain: the module must generate at least 8 trades on a 10,000-candle sample.
  If your filter would produce fewer, loosen it.
- run_backtest summary must report win_rate as a percentage (0-100) and net_pnl in
  quote currency (not a fraction).
- The reason must be a concise plain-English summary of the new development.
  Do NOT paste code, function names or diffs into the reason.
- If no logic change is justified, return {{"reason": "no change", "code": ""}}.

Return JSON ONLY:
{{"reason": "what logic changed and why", "code": "complete python module"}}
"""


def _strip_code(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _parse_generation(text: str) -> Optional[Dict[str, str]]:
    cleaned = (text or "").strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    code = _strip_code(data.get("code") or "")
    if not code:
        return None
    if "def evaluate_latest_signal" not in code or "def run_backtest" not in code:
        return None
    return {"reason": str(data.get("reason") or "AI logic update"), "code": code}


def _safe_code(code: str) -> Optional[str]:
    """Compile and reject obviously unsafe/unsupported generated modules."""
    try:
        compile(code, "<ai-logic>", "exec")
    except SyntaxError as exc:
        return f"SyntaxError: {exc}"
    lowered = code.lower()
    for token in ("import os", "import sys", "import subprocess", "import socket", "importlib", "eval(", "exec(", "open("):
        if token in lowered:
            return f"forbidden construct: {token}"
    return None


def generate_logic(
    key: str, snapshot: Dict[str, Any], ai_row: Dict[str, Any], model: str, feedback: str = ""
) -> Optional[Dict[str, str]]:
    try:
        from trading.services.ai_coach import _call_gemini

        prompt = _build_prompt(key, snapshot, ai_row, feedback=feedback)
        models = (
            "gemini-3.1-pro-preview",
            "gemini-3.8-flash",
            "gemini-3.5-flash",
            "gemini-flash-lite-latest",
        )
        for candidate_model in models:
            try:
                text, used_model = _call_gemini(
                    [{"text": prompt}],
                    max_output_tokens=16384,
                    models=(candidate_model,),
                )
            except Exception as exc:
                logger.debug("Logic model %s failed for %s: %s", candidate_model, key, exc)
                continue
            parsed = _parse_generation(text)
            if not parsed:
                logger.debug("Logic model %s returned unparseable code for %s", candidate_model, key)
                continue
            problem = _safe_code(parsed["code"])
            if problem:
                # One repair pass with the same model.
                repair = (
                    f"{prompt}\n\nYour previous module was rejected: {problem}. "
                    "Return the corrected complete JSON now. The code MUST be valid Python "
                    "and implement both functions."
                )
                try:
                    text, used_model = _call_gemini(
                        [{"text": repair}, {"text": parsed["code"][:14000]}],
                        max_output_tokens=16384,
                        models=(candidate_model,),
                    )
                    parsed = _parse_generation(text)
                    if not parsed:
                        continue
                    problem = _safe_code(parsed["code"])
                except Exception:
                    problem = "repair failed"
                if problem:
                    logger.warning("AI logic for %s still invalid with %s: %s", key, candidate_model, problem)
                    continue
            parsed["model"] = used_model
            return parsed
        return None
    except Exception as exc:
        logger.warning("AI logic generation failed for %s: %s", key, exc)
        return None


def _candidate_metrics(
    key: str, code: str, holdout, symbol: str, params: Dict[str, Any], fee_pct: float
) -> Optional[Dict[str, Any]]:
    """Run the candidate module in a subprocess so bad code cannot kill the worker."""
    global _LAST_CANDIDATE_ERROR
    tmpdir = Path(tempfile.mkdtemp(prefix="ai_logic_"))
    code_path = tmpdir / "candidate.py"
    df_path = tmpdir / "holdout.pkl"
    params_path = tmpdir / "params.json"
    out_path = tmpdir / "result.json"
    try:
        code_path.write_text(code, encoding="utf-8")
        with df_path.open("wb") as fh:
            pickle.dump(holdout, fh)
        params_path.write_text(json.dumps(params, default=str), encoding="utf-8")
        script = """
import importlib.util, json, pickle, sys
code_path, df_path, params_path, out_path, symbol, fee = sys.argv[1:7]
spec = importlib.util.spec_from_file_location("_ai_candidate", code_path)
mod = importlib.util.module_from_spec(spec)
sys.modules["_ai_candidate"] = mod
spec.loader.exec_module(mod)
with open(df_path, "rb") as fh:
    df = pickle.load(fh)
with open(params_path) as fh:
    params = json.load(fh)
res = mod.run_backtest(df, symbol=symbol, qty=1.0, fee_pct=float(fee), **params)
summary = res.get("summary") or {}
with open(out_path, "w") as fh:
    json.dump(summary, fh)
"""
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(settings.BASE_DIR),
            "DJANGO_SETTINGS_MODULE": "stockgame.settings",
            "HOME": os.environ.get("HOME", ""),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                script,
                str(code_path),
                str(df_path),
                str(params_path),
                str(out_path),
                symbol,
                str(fee_pct),
            ],
            cwd=str(settings.BASE_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode != 0 or not out_path.exists():
            _LAST_CANDIDATE_ERROR = (proc.stderr or "candidate failed to run")[-700:]
            logger.warning("AI logic candidate failed for %s: %s", key, _LAST_CANDIDATE_ERROR)
            return None
        summary = json.loads(out_path.read_text(encoding="utf-8"))
        metrics = _summary({"summary": summary})
        # Accept both 0.53 and 53.0 as win-rate formats from generated code.
        if 0 < metrics["win_rate"] <= 1.0 and metrics["trades"] > 0:
            metrics["win_rate"] *= 100.0
        return metrics
    except Exception as exc:
        _LAST_CANDIDATE_ERROR = str(exc)[:700]
        logger.warning("AI logic candidate error for %s: %s", key, exc)
        return None
    finally:
        for path in (code_path, df_path, params_path, out_path):
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
        try:
            tmpdir.rmdir()
        except Exception:
            pass


def evolve_logic(snapshot: Dict[str, Any], ai: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Generate, validate and activate AI logic modules for flagged strategies."""
    from trading.models import BotConfig

    analysis = ai.get("analysis") or {}
    applied: List[Dict[str, Any]] = []
    candidates = []
    for strat in snapshot["strategies"]:
        row = analysis.get(strat["key"]) or {}
        flag = row.get("logic_change_needed")
        if isinstance(flag, str):
            flag = flag.strip().lower() in ("true", "1", "yes", "on")
        if flag:
            candidates.append(strat)
    if not candidates and snapshot["strategies"]:
        # Always explore one logic change per cycle, targeting the weakest strategy.
        weakest = min(
            snapshot["strategies"],
            key=lambda s: (s["recent_stats"]["win_rate"], s["recent_stats"]["net_pnl"]),
        )
        candidates.append(weakest)
    for strat in candidates:
        key = strat["key"]
        row = analysis.get(key) or {}
        bot = BotConfig.objects.filter(strategy_type=key, is_active=True).order_by("id").first()
        if bot is None:
            continue
        try:
            from trading.services.strategy_report import _history

            df = _history(bot.symbol, bot.interval)
        except Exception as exc:
            logger.debug("Holdout history unavailable for %s: %s", key, exc)
            continue
        holdout = df.tail(10000)
        if len(holdout) < 500:
            continue
        params = dict(bot.strategy_params or {})
        fee = float(bot.fee_pct or 0.0005)
        try:
            before = _summary(run_backtest(key, holdout, bot.symbol, params, 1.0, fee))
        except Exception as exc:
            logger.warning("Baseline logic backtest failed for %s: %s", key, exc)
            continue
        feedback = ""
        generated = None
        after = None
        last_reason = ""
        for _attempt in range(4):
            generated = generate_logic(
                key, snapshot, row, ai.get("model") or "", feedback=feedback
            )
            if not generated:
                break
            last_reason = generated["reason"]
            after = _candidate_metrics(key, generated["code"], holdout, bot.symbol, params, fee)
            if after is None:
                feedback = (
                    "Your module failed to run on the 10,000-candle holdout. "
                    f"Exact error: {_LAST_CANDIDATE_ERROR}. Fix it, keep both functions, "
                    "and return valid Python."
                )
                continue
            if after["trades"] < 3:
                feedback = (
                    f"Your module produced only {after['trades']} trades on the holdout. Loosen "
                    "entry filters so it produces at least 10 trades. Do not abstain."
                )
                continue
            positive = after["net"] >= 1.0
            loss_cut = (
                before["net"] < 0
                and after["net"] < 0
                and after["net"] >= before["net"] * 0.6
            )
            improved = (
                (positive or loss_cut)
                and after["net"] > before["net"]
                and after["win_rate"] >= before["win_rate"] - 2.0
                and after["drawdown"] <= max(before["drawdown"] * 1.5, 1.0)
                and after.get("ab_ratio", 0.0) >= before.get("ab_ratio", 0.0)
                and after.get("d_ratio", 0.0) <= before.get("d_ratio", 0.0)
            )
            if improved:
                break
            feedback = (
                f"Holdout did not improve. Current logic: net {before['net']:.2f}, "
                f"win {before['win_rate']:.1f}%, drawdown {before['drawdown']:.2f}. "
                f"Your candidate: net {after['net']:.2f}, win {after['win_rate']:.1f}%, "
                f"drawdown {after['drawdown']:.2f}, A/B {after.get('ab_ratio', 0.0):.1f}%, D {after.get('d_ratio', 0.0):.1f}%. "
                "Make a SMALL targeted change to the existing logic; do not rewrite the whole strategy. "
                "Your goal is to increase A/B graded trades and reduce C/D losers while improving net."
            )
        if generated is None:
            applied.append(
                {"strategy": key, "applied": False, "reason": row.get("logic_reason") or "AI declined a logic change", "before": before, "after": None, "version": None}
            )
            continue
        if after is None:
            applied.append(
                {"strategy": key, "applied": False, "reason": last_reason + " (candidate failed to run)", "before": before, "after": None, "version": None}
            )
            continue
        if not (
            after["trades"] >= 3
            and (after["net"] >= 1.0 or (before["net"] < 0 and after["net"] < 0 and after["net"] >= before["net"] * 0.6))
            and after["net"] > before["net"]
            and after["win_rate"] >= before["win_rate"] - 2.0
            and after["drawdown"] <= max(before["drawdown"] * 1.5, 1.0)
            and after.get("ab_ratio", 0.0) >= before.get("ab_ratio", 0.0)
            and after.get("d_ratio", 0.0) <= before.get("d_ratio", 0.0)
        ):
            applied.append(
                {"strategy": key, "applied": False, "reason": last_reason + " (rejected after holdout validation)", "before": before, "after": after, "version": None}
            )
            continue
        try:
            version = activate(
                key,
                generated["code"],
                model=generated.get("model") or ai.get("model") or "",
                reason=generated["reason"],
                before=before,
                after=after,
            )
        except Exception as exc:
            logger.warning("Could not activate AI logic for %s: %s", key, exc)
            continue
        applied.append(
            {
                "strategy": key,
                "applied": True,
                "version": version.version,
                "reason": generated["reason"],
                "before": before,
                "after": after,
            }
        )
    return applied
