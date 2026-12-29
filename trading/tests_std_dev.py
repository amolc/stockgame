"""Regression tests for the Standard Deviation execution/stops audit."""

import numpy as np
import pandas as pd
from django.test import SimpleTestCase

from trading.services.heikin_ashi import to_heikin_ashi
from trading.services.std_dev_strategy_service import StdDevStrategyService as StdDev


def _trend_frame(n=260, step=0.4):
    idx = pd.date_range("2026-01-01", periods=n, freq="15min", tz="UTC")
    close = 100 + np.arange(n) * step + np.sin(np.arange(n) / 3.0) * 0.2
    return pd.DataFrame(
        {
            "open": close - 0.15,
            "high": close + 0.35,
            "low": close - 0.35,
            "close": close,
            "volume": np.full(n, 100.0),
        },
        index=idx,
    )


class StdDevExecutionPriceTests(SimpleTestCase):
    def _evaluate(self, df, **overrides):
        params = dict(
            deviation_factor=1.0,
            chunk_size=500,
            rolling=True,
            min_degree=0.0,
            use_slope=False,
            slope_lookback=50,
            entry_vwap_window=10,
            exit_vwap_window=5,
            entry_confirm_bars=0,
            exit_confirm_bars=0,
            exit_body_multiplier=0.75,
            profit_arm_sigma=1.0,
            profit_giveback_sigma=0.5,
            exit_trend_gate=0,
            stop_loss_sigma=2.0,
            vwap_state_entry=True,
            use_adx=True,
            adx_threshold=0.0,
            entry_buffer_sigma=0.0,
            band_cross_sigma=0.0,
            vol_stop_distance=0.1,
            min_distance=0.1,
        )
        params.update(overrides)
        return StdDev.evaluate_latest_signal(df, **params)

    def test_signal_price_is_real_close_not_heikin_ashi(self):
        df = _trend_frame()
        res = self._evaluate(df)
        self.assertEqual(res["signal"], "BUY")
        real_close = float(df["close"].iloc[-2])
        ha_close = float(to_heikin_ashi(df)["close"].iloc[-2])
        self.assertAlmostEqual(res["price"], real_close, places=8)
        self.assertNotAlmostEqual(res["price"], ha_close, places=6)

    def test_stop_distance_uses_the_wider_sigma_stop(self):
        df = _trend_frame()
        res = self._evaluate(df, vol_stop_distance=0.05, min_distance=0.05)
        self.assertGreater(res["stop_distance"], 0.05)
        # The stored stop must match the plan shown in the signal reason.
        planned = float(res["reason"].split("SL $")[1].split(" ")[0].replace(",", ""))
        self.assertAlmostEqual(planned, float(res["price"]) - res["stop_distance"], places=2)

    def test_hard_target_is_opt_in(self):
        df = _trend_frame()
        no_target = self._evaluate(df)
        self.assertIsNone(no_target["target_distance"])
        with_target = self._evaluate(df, use_hard_target=True)
        self.assertIsNotNone(with_target["target_distance"])
