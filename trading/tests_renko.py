"""Regression tests for the Renko execution audit fixes."""

import numpy as np
import pandas as pd
from django.test import SimpleTestCase

from trading.services.heikin_ashi import to_heikin_ashi
from trading.services.renko_strategy_service import RenkoStrategyService as Renko


def _frame(n=400, seed=12):
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(0.02, 0.6, n))
    idx = pd.date_range("2026-01-01", periods=n, freq="3min", tz="UTC")
    return pd.DataFrame(
        {
            "open": close + rng.normal(0, 0.1, n),
            "high": close + abs(rng.normal(0.3, 0.1, n)),
            "low": close - abs(rng.normal(0.3, 0.1, n)),
            "close": close,
            "volume": rng.uniform(50, 150, n),
        },
        index=idx,
    )


PARAMS = dict(
    renko_timeframe="3min",
    brick_multiplier=1.0,
    entry_bricks=1,
    exit_bricks=2,
    htf_vwap_timeframe="15min",
    htf_vwap_window=8,
    entry_vwap_window=8,
    stop_loss_bricks=2.0,
    profit_arm_bricks=2.0,
    profit_giveback_bricks=1.0,
    vol_stop_distance=0.1,
)


def _signal_frame():
    """Slice the frame so the latest bar is a confirmed Renko BUY signal."""
    df = _frame()
    calc = Renko.prepare_dataframe(to_heikin_ashi(df), **{
        k: PARAMS[k] for k in (
            "renko_timeframe", "brick_multiplier", "entry_bricks", "exit_bricks",
            "htf_vwap_timeframe", "htf_vwap_window", "entry_vwap_window",
        )
    })
    positions = np.where(~calc["buy_signal"].isna())[0]
    return df.iloc[: int(positions[-1]) + 1]


class RenkoExecutionTests(SimpleTestCase):
    def test_price_is_real_close_not_heikin_ashi(self):
        df = _signal_frame()
        res = Renko.evaluate_latest_signal(df, **PARAMS)
        self.assertEqual(res["signal"], "BUY")
        self.assertAlmostEqual(res["price"], float(df["close"].iloc[-1]), places=8)
        ha_close = float(to_heikin_ashi(df)["close"].iloc[-1])
        self.assertNotAlmostEqual(res["price"], ha_close, places=6)

    def test_stop_distance_uses_brick_and_vol_floor(self):
        df = _signal_frame()
        res = Renko.evaluate_latest_signal(df, **PARAMS)
        self.assertEqual(res["signal"], "BUY")
        self.assertGreaterEqual(res["stop_distance"], 0.1)

    def test_no_hard_target_is_stored(self):
        df = _signal_frame()
        res = Renko.evaluate_latest_signal(df, **PARAMS)
        self.assertEqual(res["signal"], "BUY")
        self.assertIsNone(res["target_distance"])
