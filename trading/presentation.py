"""Presentation helpers for rendering trading signal values in the web UI."""

import re

from django.utils.safestring import mark_safe


_SLOPE_RE = re.compile(r"\bS([+\-])\s+([0-9.]+)°")
_LEGACY_SLOPE_RE = re.compile(r"Slope (positive|negative) \(([+-]?[0-9.]+)°\)")


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _money(value: float) -> str:
    return f"${value:,.2f}"


def _slope_badge(message: str) -> str:
    message = message or ""
    match = _SLOPE_RE.search(message)
    if match:
        sign, degree = match.group(1), match.group(2)
    else:
        legacy = _LEGACY_SLOPE_RE.search(message)
        if not legacy:
            return ""
        sign = "+" if legacy.group(1) == "positive" else "-"
        degree = legacy.group(2).lstrip("+-")
    tone = "bg-emerald-500/20 text-emerald-300" if sign == "+" else "bg-rose-500/20 text-rose-300"
    return (
        f'<span class="inline-flex items-center px-1.5 py-0.5 rounded {tone} '
        f'text-[10px] font-bold font-mono" title="slope">S{sign} {degree}°</span>'
    )


def _state_badge(message: str) -> str:
    message = message or ""
    if "In LONG" in message:
        return (
            '<span class="inline-flex items-center px-1.5 py-0.5 rounded '
            'bg-emerald-500/15 text-emerald-300 text-[10px] font-semibold">LONG</span>'
        )
    if "In SHORT" in message:
        return (
            '<span class="inline-flex items-center px-1.5 py-0.5 rounded '
            'bg-rose-500/15 text-rose-300 text-[10px] font-semibold">SHORT</span>'
        )
    if "Wait" in message:
        return (
            '<span class="inline-flex items-center px-1.5 py-0.5 rounded '
            'bg-gray-800 text-gray-400 text-[10px] font-semibold">Wait</span>'
        )
    return ""


def _level_chip(label: str, value: float) -> str:
    return (
        '<span class="inline-flex items-center px-1.5 py-0.5 rounded bg-gray-800 '
        f'text-gray-300 text-[10px] font-mono whitespace-nowrap">{label} {_money(value)}</span>'
    )


def _close_chip(close: float, sigma: float) -> str:
    return (
        '<span class="inline-flex items-center px-1.5 py-0.5 rounded bg-amber-400/25 '
        'text-amber-200 text-[10px] font-mono font-bold ring-1 ring-amber-400/40 '
        f'whitespace-nowrap" title="current close">Close {_money(close)} ({sigma:+.2f}σ)</span>'
    )


def stddev_band_ladder_html(price, fast_ema, slow_ema, message: str = ""):
    """Return a colored -2σ..+2σ ladder with the current close slotted in.

    ``fast_ema`` stores the StdDev middle (VWAP) and ``slow_ema`` the +1σ band.
    Returns ``None`` when the values cannot form a valid channel so callers can
    fall back to the plain message text.
    """
    close = _num(price)
    mid = _num(fast_ema)
    upper = _num(slow_ema)
    if close is None or mid is None or upper is None or upper <= mid:
        return None

    dev = upper - mid
    lower = mid - dev
    upper_two = mid + dev * 2.0
    lower_two = mid - dev * 2.0
    sigma = (close - mid) / dev

    levels = [
        ("-2σ", lower_two),
        ("-1σ", lower),
        ("Mid", mid),
        ("+1σ", upper),
        ("+2σ", upper_two),
    ]
    chips = []
    placed = False
    for label, value in levels:
        if not placed and close < value:
            chips.append(_close_chip(close, sigma))
            placed = True
        chips.append(_level_chip(label, value))
    if not placed:
        chips.append(_close_chip(close, sigma))

    return mark_safe(
        '<span class="inline-flex flex-wrap items-center gap-1">'
        + _slope_badge(message)
        + _state_badge(message)
        + "".join(chips)
        + "</span>"
    )
