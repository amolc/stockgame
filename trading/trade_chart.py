"""Chart data helpers for the public trade cards (Renko bricks + VWAP lines)."""

from __future__ import annotations

import math
from typing import Any

import pandas as pd


def rolling_vwap(df: pd.DataFrame, window: int = 21) -> pd.Series:
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = typical * df["volume"]
    vol = df["volume"].rolling(window, min_periods=1).sum()
    pvw = pv.rolling(window, min_periods=1).sum()
    return (pvw / vol.replace(0, math.nan)).ffill()


def anchored_vwap_1h(df: pd.DataFrame) -> pd.Series:
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = typical * df["volume"]
    bucket = df.index.floor("1h")
    cum_pv = pv.groupby(bucket).cumsum()
    cum_vol = df["volume"].groupby(bucket).cumsum()
    return (cum_pv / cum_vol.replace(0, math.nan)).ffill()


def estimate_brick_size(df: pd.DataFrame, multiplier: float = 2.0) -> float:
    if len(df) == 0:
        return 0.0
    trs = []
    prev_close = None
    for high, low, close in zip(df["high"], df["low"], df["close"]):
        if prev_close is None:
            trs.append(float(high) - float(low))
        else:
            trs.append(max(
                float(high) - float(low),
                abs(float(high) - prev_close),
                abs(float(low) - prev_close),
            ))
        prev_close = float(close)
    trs.sort()
    median = trs[len(trs) // 2] if trs else 0.0
    return max(1e-9, median * max(1e-6, float(multiplier)))


def build_renko_bricks(df: pd.DataFrame, brick_size: float) -> list[dict[str, Any]]:
    if len(df) == 0 or brick_size <= 0:
        return []
    closes = [float(v) for v in df["close"]]
    times = [int(ts.timestamp()) for ts in df.index]
    bricks: list[dict[str, Any]] = []

    def push(i: int, open_px: float, close_px: float) -> None:
        bricks.append({
            "time": times[i],
            "raw_idx": i,
            "open": open_px,
            "close": close_px,
            "high": max(open_px, close_px),
            "low": min(open_px, close_px),
        })

    low_px = closes[0]
    high_px = low_px + brick_size
    direction = 1
    push(0, low_px, high_px)
    for i in range(1, len(closes)):
        price = closes[i]
        if direction == 1:
            if price >= high_px + brick_size:
                steps = int((price - high_px) // brick_size)
                for _ in range(steps):
                    prev_high = high_px
                    low_px += brick_size
                    high_px += brick_size
                    push(i, prev_high, high_px)
            elif price <= low_px - brick_size:
                steps = int((low_px - price) // brick_size)
                direction = -1
                for _ in range(steps):
                    high_px = low_px
                    low_px = high_px - brick_size
                    push(i, high_px, low_px)
        else:
            if price <= low_px - brick_size:
                steps = int((low_px - price) // brick_size)
                for _ in range(steps):
                    prev_low = low_px
                    high_px -= brick_size
                    low_px -= brick_size
                    push(i, prev_low, low_px)
            elif price >= high_px + brick_size:
                steps = int((price - high_px) // brick_size)
                direction = 1
                for _ in range(steps):
                    low_px = high_px
                    high_px = low_px + brick_size
                    push(i, low_px, high_px)
    return bricks
