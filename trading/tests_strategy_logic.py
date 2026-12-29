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
