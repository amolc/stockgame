"""Price pivot detection helpers."""

from typing import Any, Dict, List, Sequence

import math


def find_pivots(
    high: Sequence[float],
    low: Sequence[float],
    left: int = 2,
    right: int = 2,
) -> List[Dict[str, Any]]:
    """Find swing high/low pivots using ``left`` bars before and ``right`` after.

    A pivot high is a candle whose high is strictly greater than the highs of the
    previous ``left`` candles and the following ``right`` candles. A pivot low is
    the mirror image using the lows. Returns dicts with ``index``, ``kind``
    (``"high"``/``"low"``) and ``price``.
    """
    n = min(len(high), len(low))
    left = max(1, int(left))
    right = max(1, int(right))
    pivots: List[Dict[str, Any]] = []

    for i in range(left, n - right):
        hi = float(high[i])
        if math.isfinite(hi) and all(
            hi > float(high[i - k]) for k in range(1, left + 1)
        ) and all(hi > float(high[i + k]) for k in range(1, right + 1)):
            pivots.append({"index": i, "kind": "high", "price": hi})

        lo = float(low[i])
        if math.isfinite(lo) and all(
            lo < float(low[i - k]) for k in range(1, left + 1)
        ) and all(lo < float(low[i + k]) for k in range(1, right + 1)):
            pivots.append({"index": i, "kind": "low", "price": lo})

    return pivots


def find_stddev_pivots(
    df,
    left: int = 2,
    right: int = 2,
    require_reversal: bool = False,
):
    """Find swing pivots that sit outside the ±2σ StdDev bands.

    A high pivot is kept only when its high is **above the +2σ band**; a low
    pivot is kept only when its low is **below the -2σ band**. When
    ``require_reversal`` is true an additional colour check is applied: the
    pivot candle must be red for a high (end of up-trend) and green for a low
    (start of reversal).
    """
    required = {"high", "low", "uppertwo", "lowertwo"}
    if require_reversal:
        required.update({"open", "close"})
    if df is None or len(df) == 0 or not required.issubset(df.columns):
        return []

    open_ = df["open"].to_numpy(dtype=float) if "open" in df.columns else None
    high = df["high"].to_numpy(dtype=float)
    low = df["low"].to_numpy(dtype=float)
    close = df["close"].to_numpy(dtype=float) if "close" in df.columns else None
    upper2 = df["uppertwo"].to_numpy(dtype=float)
    lower2 = df["lowertwo"].to_numpy(dtype=float)

    filtered: List[Dict[str, Any]] = []
    for pivot in find_pivots(high, low, left=left, right=right):
        i = pivot["index"]
        band_up = float(upper2[i])
        band_dn = float(lower2[i])
        if pivot["kind"] == "high":
            if not math.isfinite(band_up) or high[i] <= band_up:
                continue
            if require_reversal and not (close[i] < open_[i]):
                continue
        else:
            if not math.isfinite(band_dn) or low[i] >= band_dn:
                continue
            if require_reversal and not (close[i] > open_[i]):
                continue
        filtered.append(pivot)

    return filtered
