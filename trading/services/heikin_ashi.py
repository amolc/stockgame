"""Heikin-Ashi candle transformation helpers."""

import numpy as np
import pandas as pd


def to_heikin_ashi(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy of ``df`` with its OHLC columns converted to Heikin-Ashi.

    The index, volume, and any extra columns are preserved. The input frame must
    contain ``open``, ``high``, ``low`` and ``close`` columns.
    """
    if df is None or len(df) == 0:
        return df.copy() if isinstance(df, pd.DataFrame) else df

    required = {"open", "high", "low", "close"}
    if not required.issubset(df.columns):
        return df.copy()

    out = df.copy()
    o = out["open"].to_numpy(dtype=float)
    h = out["high"].to_numpy(dtype=float)
    l = out["low"].to_numpy(dtype=float)
    c = out["close"].to_numpy(dtype=float)

    ha_close = (o + h + l + c) / 4.0
    ha_open = np.empty_like(ha_close)
    if len(ha_close) > 0:
        ha_open[0] = (o[0] + c[0]) / 2.0
        for i in range(1, len(ha_close)):
            ha_open[i] = (ha_open[i - 1] + ha_close[i - 1]) / 2.0
    ha_high = np.maximum.reduce([h, ha_open, ha_close])
    ha_low = np.minimum.reduce([l, ha_open, ha_close])

    out["open"] = ha_open
    out["high"] = ha_high
    out["low"] = ha_low
    out["close"] = ha_close
    return out
