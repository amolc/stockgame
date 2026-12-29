"""Regression tests for the multi-timeframe strategy audit fixes."""

import numpy as np
import pandas as pd
from django.test import SimpleTestCase

from trading.services.multi_timeframe_strategy_service import (
    DEFAULTS,
    MultiTimeframeStrategyService as MTF,
)


def _row(close):
    return {
        "close": close,
        "atr": 1.0,
        "ema_fast": 50.0,
        "ema_medium": 50.0,
    }


def _frame(n=320):
    rng = np.random.default_rng(7)
    closes = 100 + np.cumsum(rng.normal(0, 0.5, n))
    idx = pd.date_range("2026-01-01", periods=n, freq="15min", tz="UTC")
    high = closes + rng.uniform(0.1, 0.6, n)
    low = closes - rng.uniform(0.1, 0.6, n)
    return pd.DataFrame(
        {
            "open": closes + rng.normal(0, 0.1, n),
            "high": high,
            "low": low,
            "close": closes,
            "volume": rng.uniform(10, 100, n),
        },
        index=idx,
    )


class MultiTimeframeDefaultsTests(SimpleTestCase):
    def test_audited_defaults(self):
        self.assertEqual(DEFAULTS["sl_atr_mult"], 3.0)
        self.assertEqual(DEFAULTS["trail_atr_mult"], 5.0)
        self.assertEqual(DEFAULTS["trail_arm_r"], 1.0)
        self.assertEqual(DEFAULTS["breakeven_r"], 1.0)
        self.assertFalse(DEFAULTS["use_ema_exit"])
        self.assertEqual(DEFAULTS["tp_r"], 3.0)
        self.assertEqual(DEFAULTS["rsi_long_high"], 68.0)
        self.assertEqual(DEFAULTS["rsi_short_low"], 32.0)


class MultiTimeframeExitTests(SimpleTestCase):
    def setUp(self):
        self.params = {
            **DEFAULTS,
            "sl_atr_mult": 3.0,
            "trail_atr_mult": 1.0,
            "trail_arm_r": 1.0,
            "breakeven_r": 0.0,
            "tp_r": 0.0,
            "use_ema_exit": False,
            "max_hold_bars": 100,
        }

    def test_trailing_does_not_arm_before_one_r(self):
        state = {"entry": 100.0, "stop": 97.0, "risk": 3.0, "best": 100.0, "bars": 0}
        sig, _, _ = MTF._step_exit("LONG", _row(101.2), state, self.params)
        self.assertIsNone(sig)
        sig, _, _ = MTF._step_exit("LONG", _row(101.0), state, self.params)
        self.assertIsNone(sig)

    def test_trailing_arms_after_one_r_and_exits_pullback(self):
        state = {"entry": 100.0, "stop": 97.0, "risk": 3.0, "best": 100.0, "bars": 0}
        sig, _, _ = MTF._step_exit("LONG", _row(104.0), state, self.params)
        self.assertIsNone(sig)
        self.assertAlmostEqual(state["stop"], 103.0)
        sig, _, _ = MTF._step_exit("LONG", _row(102.5), state, self.params)
        self.assertEqual(sig, "BUYCLOSE")

    def test_breakeven_stop_after_one_r(self):
        params = {**self.params, "breakeven_r": 1.0, "trail_arm_r": 99.0}
        state = {"entry": 100.0, "stop": 97.0, "risk": 3.0, "best": 100.0, "bars": 0}
        sig, _, _ = MTF._step_exit("LONG", _row(103.5), state, params)
        self.assertIsNone(sig)
        self.assertEqual(state["stop"], 100.0)
        sig, _, _ = MTF._step_exit("LONG", _row(99.0), state, params)
        self.assertEqual(sig, "BUYCLOSE")

    def test_ema_exit_is_disabled_by_default(self):
        params = {**self.params, "max_hold_bars": 100}
        state = {"entry": 100.0, "stop": 90.0, "risk": 10.0, "best": 100.0, "bars": 0}
        sig, _, _ = MTF._step_exit(
            "LONG", {"close": 100.0, "atr": 1.0, "ema_fast": 40.0, "ema_medium": 60.0}, state, params
        )
        self.assertIsNone(sig)


class MultiTimeframeEntryFilterTests(SimpleTestCase):
    def test_adx_bounds_block_all_entries(self):
        df = _frame()
        too_low = MTF._prepare(df, {**DEFAULTS, "adx_max_entry": 0.0})
        warm = too_low["adx"] > 0
        self.assertFalse(bool((too_low["long_entry"] & warm).any()))
        self.assertFalse(bool((too_low["short_entry"] & warm).any()))

        too_high = MTF._prepare(df, {**DEFAULTS, "adx_min_entry": 101.0})
        self.assertFalse(bool(too_high["long_entry"].any()))
        self.assertFalse(bool(too_high["short_entry"].any()))
