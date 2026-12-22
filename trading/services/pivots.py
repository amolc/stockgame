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
    sigma: float = 2.0,
):
    """Find swing pivots that sit outside the ``±sigma`` StdDev bands.

    By default (``sigma=2.0``) a high pivot is kept only when its high is
    **above the +2σ band** (``uppertwo``) and a low pivot when its low is
    **below the -2σ band** (``lowertwo``). When ``sigma <= 1.0`` the ±1σ bands
    (``upper`` / ``lower``) are used instead, and each returned pivot includes
    ``band`` (``"2σ"`` if also outside ±2σ, else ``"1σ"``). When
    ``require_reversal`` is true an additional colour check is applied: the
    pivot candle must be red for a high (end of up-trend) and green for a low
    (start of reversal).
    """
    use_one_sigma = float(sigma) <= 1.0
    up_col = "upper" if use_one_sigma else "uppertwo"
    dn_col = "lower" if use_one_sigma else "lowertwo"
    required = {"high", "low", up_col, dn_col}
    if require_reversal:
        required.update({"open", "close"})
    if df is None or len(df) == 0 or not required.issubset(df.columns):
        return []

    open_ = df["open"].to_numpy(dtype=float) if "open" in df.columns else None
    high = df["high"].to_numpy(dtype=float)
    low = df["low"].to_numpy(dtype=float)
    close = df["close"].to_numpy(dtype=float) if "close" in df.columns else None
    upper_band = df[up_col].to_numpy(dtype=float)
    lower_band = df[dn_col].to_numpy(dtype=float)
    upper2 = df["uppertwo"].to_numpy(dtype=float) if "uppertwo" in df.columns else None
    lower2 = df["lowertwo"].to_numpy(dtype=float) if "lowertwo" in df.columns else None

    filtered: List[Dict[str, Any]] = []
    for pivot in find_pivots(high, low, left=left, right=right):
        i = pivot["index"]
        band_up = float(upper_band[i])
        band_dn = float(lower_band[i])
        if pivot["kind"] == "high":
            if not math.isfinite(band_up) or high[i] <= band_up:
                continue
            if require_reversal and not (close[i] < open_[i]):
                continue
            is_two = upper2 is not None and math.isfinite(float(upper2[i])) and high[i] > float(upper2[i])
        else:
            if not math.isfinite(band_dn) or low[i] >= band_dn:
                continue
            if require_reversal and not (close[i] > open_[i]):
                continue
            is_two = lower2 is not None and math.isfinite(float(lower2[i])) and low[i] < float(lower2[i])
        pivot["band"] = "2σ" if is_two else "1σ"
        filtered.append(pivot)

    return filtered
