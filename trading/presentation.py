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


def renko_signal_detail_html(price, details, message: str = ""):
    """Render Renko state chips (direction, streak, brick, VWAP) for a SignalLog."""
    details = details or {}
    if not details:
        return None

    chips = []
    rd = details.get("renko_dir")
    streak = details.get("renko_streak")
    if rd is not None:
        direction = "GREEN" if int(rd) >= 0 else "RED"
        tone = (
            "bg-emerald-500/20 text-emerald-300 ring-emerald-400/40"
            if direction == "GREEN"
            else "bg-rose-500/20 text-rose-300 ring-rose-400/40"
        )
        streak_txt = f" {int(streak)}b" if streak is not None else ""
        tf = details.get("renko_timeframe", "")
        tf_txt = f" {tf}" if tf else ""
        chips.append(
            f'<span class="inline-flex items-center px-1.5 py-0.5 rounded {tone} '
            f'text-[10px] font-bold font-mono ring-1 whitespace-nowrap" title="Renko direction">'
            f"{direction}{streak_txt}{tf_txt}</span>"
        )

    brick = _num(details.get("renko_brick_size"))
    if brick is not None:
        chips.append(_level_chip("Brick", brick))

    vwap = _num(details.get("vwap_1h"))
    if vwap is not None:
        htf = details.get("htf_vwap_timeframe", "")
        label = f"VWAP {htf}".strip()
        chips.append(_level_chip(label, vwap))

    if details.get("is_intrabar_exit"):
        chips.append(
            '<span class="inline-flex items-center px-1.5 py-0.5 rounded bg-amber-500/20 '
            'text-amber-300 text-[10px] font-bold font-mono ring-1 ring-amber-400/40 '
            'whitespace-nowrap">EXIT</span>'
        )

    close = _num(price)
    if close is not None:
        chips.append(
            '<span class="inline-flex items-center px-1.5 py-0.5 rounded bg-gray-800 '
            f'text-gray-200 text-[10px] font-mono whitespace-nowrap">Close {_money(close)}</span>'
        )

    if not chips:
        return None
    return mark_safe(
        '<span class="inline-flex flex-wrap items-center gap-1">'
        + "".join(chips)
        + "</span>"
    )
