"""Runtime dispatch for core strategies and AI-generated logic versions."""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from django.conf import settings

logger = logging.getLogger(__name__)

GENERATED_DIR = Path(settings.BASE_DIR) / "trading" / "services" / "generated"
CORE_CLASSES = {
    "stddev": (
        "trading.services.std_dev_strategy_service",
        "StdDevStrategyService",
    ),
    "renko": (
        "trading.services.renko_strategy_service",
        "RenkoStrategyService",
    ),
    "multi_timeframe": (
        "trading.services.multi_timeframe_strategy_service",
        "MultiTimeframeStrategyService",
    ),
}
_MODULE_CACHE: Dict[str, tuple[int, Any]] = {}


def _core_class(strategy_key: str):
    module_name, class_name = CORE_CLASSES[strategy_key]
    module = __import__(module_name, fromlist=[class_name])
    return getattr(module, class_name)


def _active_row(strategy_key: str):
    from trading.models import StrategyLogicVersion

    return (
        StrategyLogicVersion.objects.filter(strategy_type=strategy_key, active=True)
        .order_by("-version")
        .first()
    )


def _load_module(strategy_key: str) -> Optional[Any]:
    row = _active_row(strategy_key)
    if row is None:
        _MODULE_CACHE.pop(strategy_key, None)
        return None
    cached = _MODULE_CACHE.get(strategy_key)
    if cached and cached[0] == row.version:
        return cached[1]
    path = GENERATED_DIR / f"{strategy_key}_v{row.version}.py"
    try:
        GENERATED_DIR.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(row.code, encoding="utf-8")
        name = f"_ai_logic_{strategy_key}_{row.version}"
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ImportError("could not build module spec")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        _MODULE_CACHE[strategy_key] = (row.version, module)
        return module
    except Exception as exc:
        logger.exception("AI logic for %s v%s failed to load: %s", strategy_key, row.version, exc)
        row.active = False
        row.save(update_fields=["active"])
        return None


def _summary(result: Dict[str, Any]) -> Dict[str, Any]:
    summary = result.get("summary") or {}
    grades = {"A": 0, "B": 0, "C": 0, "D": 0}
    for trade in result.get("recent_trades") or []:
        if trade.get("status") != "CLOSED":
            continue
        pct = trade.get("pnl_pct")
        if pct is None:
            try:
                cost = float(trade.get("entry_price") or 0) * float(trade.get("quantity") or 1)
                pct = float(trade.get("pnl") or 0) / cost * 100.0 if cost else None
            except (TypeError, ValueError, ZeroDivisionError):
                pct = None
        if pct is None:
            continue
        if pct >= 2.0:
            grades["A"] += 1
        elif pct >= 1.0:
            grades["B"] += 1
        elif pct > 0.0:
            grades["C"] += 1
        else:
            grades["D"] += 1
    total = sum(grades.values())
    return {
        "trades": int(summary.get("total_trades") or 0),
        "win_rate": float(summary.get("win_rate") or 0.0),
        "net": float(summary.get("net_pnl") or 0.0),
        "drawdown": float(summary.get("max_drawdown") or 0.0),
        "grades": grades,
        "ab_ratio": round((grades["A"] + grades["B"]) / total * 100.0, 2) if total else 0.0,
        "d_ratio": round(grades["D"] / total * 100.0, 2) if total else 0.0,
    }


def get_active_version(strategy_key: str):
    return _active_row(strategy_key)


def activate(
    strategy_key: str,
    code: str,
    model: str = "",
    reason: str = "",
    before: Optional[dict] = None,
    after: Optional[dict] = None,
):
    """Validate syntax, version the code and make it the active live logic."""
    from trading.models import StrategyLogicVersion

    compile(code, f"<ai-logic-{strategy_key}>", "exec")
    current = (
        StrategyLogicVersion.objects.filter(strategy_type=strategy_key)
        .order_by("-version")
        .values_list("version", flat=True)
        .first()
    )
    version = (current or 0) + 1
    StrategyLogicVersion.objects.filter(strategy_type=strategy_key, active=True).update(active=False)
    row = StrategyLogicVersion.objects.create(
        strategy_type=strategy_key,
        version=version,
        code=code,
        active=True,
        model=model,
        reason=reason,
        before_summary=before or {},
        after_summary=after or {},
    )
    _MODULE_CACHE.pop(strategy_key, None)
    try:
        GENERATED_DIR.mkdir(parents=True, exist_ok=True)
        (GENERATED_DIR / f"{strategy_key}_v{version}.py").write_text(code, encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not write generated logic file for %s: %s", strategy_key, exc)
    return row


def deactivate(strategy_key: str) -> None:
    from trading.models import StrategyLogicVersion

    StrategyLogicVersion.objects.filter(strategy_type=strategy_key, active=True).update(active=False)
    _MODULE_CACHE.pop(strategy_key, None)


def evaluate(strategy_key: str, df, **kwargs) -> dict:
    """Evaluate the latest closed candle with generated logic, falling back to core."""
    module = _load_module(strategy_key)
    if module is not None and hasattr(module, "evaluate_latest_signal"):
        try:
            return module.evaluate_latest_signal(df, **kwargs)
        except Exception as exc:
            logger.exception("AI logic evaluate failed for %s; reverting to core: %s", strategy_key, exc)
            deactivate(strategy_key)
    return _core_class(strategy_key).evaluate_latest_signal(df, **kwargs)


def run_backtest(strategy_key: str, df, symbol: str, params: Dict[str, Any], qty: float, fee_pct: float) -> dict:
    """Run generated logic when present, otherwise the core backtest."""
    module = _load_module(strategy_key)
    if module is not None and hasattr(module, "run_backtest"):
        try:
            return module.run_backtest(
                df, symbol=symbol, qty=qty, fee_pct=fee_pct, **dict(params or {})
            )
        except Exception as exc:
            logger.exception("AI logic backtest failed for %s; reverting to core: %s", strategy_key, exc)
            deactivate(strategy_key)
    from trading.services.ai_coach import _run_mtf, _run_renko, _run_stddev

    runners = {
        "stddev": _run_stddev,
        "renko": _run_renko,
        "multi_timeframe": _run_mtf,
    }
    return runners[strategy_key](df, symbol, dict(params or {}), qty, fee_pct)
