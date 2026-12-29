"""Tests for AI-generated strategy logic versioning and runtime dispatch."""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase

from trading.models import StrategyLogicVersion
from trading.services import strategy_runtime
from trading.services.strategy_codegen import _parse_generation


GOOD_CODE = '''
import pandas as pd

def evaluate_latest_signal(df, **kwargs):
    return {
        "signal": "NONE",
        "reason": "ai-logic-active",
        "timestamp": df.index[-1],
        "price": float(df["close"].iloc[-1]),
        "active_price": float(df["close"].iloc[-1]),
        "fast_ema": None,
        "slow_ema": None,
        "target_distance": None,
        "stop_distance": None,
        "details": {},
    }

def run_backtest(df, symbol="", qty=1.0, fee_pct=0.0005, **params):
    return {"summary": {"total_trades": 0}, "recent_trades": []}
'''


class LogicVersionTests(TestCase):
    def setUp(self):
        StrategyLogicVersion.objects.all().delete()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patcher = patch.object(strategy_runtime, "GENERATED_DIR", Path(self.tmp.name))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        strategy_runtime._MODULE_CACHE.clear()
        self.df = __import__("pandas").DataFrame(
            {
                "open": [100.0] * 30,
                "high": [101.0] * 30,
                "low": [99.0] * 30,
                "close": [100.0] * 30,
                "volume": [10.0] * 30,
            },
            index=__import__("pandas").date_range(
                "2026-01-01", periods=30, freq="15min", tz="UTC"
            ),
        )

    def test_activate_versions_and_runtime_uses_it(self):
        v1 = strategy_runtime.activate("stddev", GOOD_CODE, model="test", reason="first")
        self.assertTrue(v1.active)
        v2 = strategy_runtime.activate("stddev", GOOD_CODE, model="test", reason="second")
        self.assertEqual(v2.version, v1.version + 1)
        v1.refresh_from_db()
        self.assertFalse(v1.active)

        result = strategy_runtime.evaluate("stddev", self.df, any="kwarg")
        self.assertEqual(result["reason"], "ai-logic-active")

    def test_bad_module_falls_back_and_deactivates(self):
        StrategyLogicVersion.objects.create(
            strategy_type="stddev",
            version=99,
            code="def broken(:\n    pass\n",
            active=True,
        )
        result = strategy_runtime.evaluate("stddev", self.df)
        self.assertIsInstance(result, dict)
        self.assertNotEqual(result.get("reason"), "ai-logic-active")
        self.assertFalse(
            StrategyLogicVersion.objects.get(strategy_type="stddev", version=99).active
        )

    def test_activate_rejects_bad_syntax(self):
        with self.assertRaises(SyntaxError):
            strategy_runtime.activate("renko", "def broken(:\n    pass", model="test")


class GenerationParseTests(TestCase):
    def test_parses_a_valid_module(self):
        payload = json.dumps({"reason": "better exits", "code": GOOD_CODE})
        parsed = _parse_generation(payload)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["reason"], "better exits")
        self.assertIn("run_backtest", parsed["code"])

    def test_rejects_code_without_interface(self):
        payload = json.dumps({"reason": "x", "code": "print('hello')"})
        self.assertIsNone(_parse_generation(payload))


class EvolveLogicTests(TestCase):
    def setUp(self):
        from decimal import Decimal

        from trading.models import BotConfig, TradingAccount

        StrategyLogicVersion.objects.all().delete()
        BotConfig.objects.all().delete()
        TradingAccount.objects.all().delete()
        acct = TradingAccount.objects.create(name="Logic Desk")
        BotConfig.objects.create(
            name="stddev bot",
            account=acct,
            symbol="BTCUSDT",
            interval="15m",
            strategy_type="stddev",
            strategy_params={},
            initial_capital=Decimal("10000"),
            current_cash=Decimal("10000"),
            is_active=True,
        )

    def _snapshot(self):
        return {
            "strategies": [
                {
                    "key": "stddev",
                    "label": "StdDev",
                    "open": [],
                    "closed": [],
                    "closed_stats": {},
                    "recent": [],
                    "recent_stats": {"win_rate": 25.0, "net_pnl": -5.0},
                }
            ]
        }

    def test_evolve_logic_attempts_weakest_strategy_and_activates(self):
        import numpy as np
        import pandas as pd
        from unittest.mock import MagicMock

        from trading.services import strategy_codegen as cg

        idx = pd.date_range("2026-01-01", periods=7000, freq="15min", tz="UTC")
        df = pd.DataFrame(
            {
                "open": np.full(7000, 100.0),
                "high": np.full(7000, 101.0),
                "low": np.full(7000, 99.0),
                "close": np.full(7000, 100.0),
                "volume": np.full(7000, 10.0),
            },
            index=idx,
        )
        ai = {"model": "test-model", "analysis": {"stddev": {"logic_change_needed": True, "diagnosis": "d"}}}
        with patch("trading.services.strategy_report._history", return_value=df), \
             patch.object(cg, "run_backtest", return_value={"summary": {"total_trades": 10, "win_rate": 30.0, "net_pnl": 5.0, "max_drawdown": 1.0}}), \
             patch.object(cg, "generate_logic", return_value={"code": GOOD_CODE, "reason": "new logic", "model": "m"}), \
             patch.object(cg, "_candidate_metrics", return_value={"trades": 10, "win_rate": 35.0, "net": 20.0, "drawdown": 1.0}), \
             patch.object(cg, "activate") as activate:
            activate.return_value = MagicMock(version=3)
            applied = cg.evolve_logic(self._snapshot(), ai)
        self.assertEqual(len(applied), 1)
        self.assertTrue(applied[0]["applied"])
        self.assertEqual(applied[0]["version"], 3)
        activate.assert_called_once()

    def test_evolve_logic_records_rejected_candidate(self):
        import numpy as np
        import pandas as pd
        from unittest.mock import MagicMock

        from trading.services import strategy_codegen as cg

        idx = pd.date_range("2026-01-01", periods=7000, freq="15min", tz="UTC")
        df = pd.DataFrame(
            {
                "open": np.full(7000, 100.0),
                "high": np.full(7000, 101.0),
                "low": np.full(7000, 99.0),
                "close": np.full(7000, 100.0),
                "volume": np.full(7000, 10.0),
            },
            index=idx,
        )
        with patch("trading.services.strategy_report._history", return_value=df), \
             patch.object(cg, "run_backtest", return_value={"summary": {"total_trades": 10, "win_rate": 30.0, "net_pnl": 5.0, "max_drawdown": 1.0}}), \
             patch.object(cg, "generate_logic", return_value={"code": GOOD_CODE, "reason": "new logic", "model": "m"}), \
             patch.object(cg, "_candidate_metrics", return_value={"trades": 10, "win_rate": 20.0, "net": 2.0, "drawdown": 1.0}), \
             patch.object(cg, "activate") as activate:
            applied = cg.evolve_logic(self._snapshot(), {"model": "m", "analysis": {}})
        self.assertEqual(len(applied), 1)
        self.assertFalse(applied[0]["applied"])
        activate.assert_not_called()
