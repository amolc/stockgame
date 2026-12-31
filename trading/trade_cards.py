"""Server-rendered sparkline cards for the public winning-trades page."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from trading.models import SignalLog


def trade_sparkline_svg(trade, width: int = 420, height: int = 120, pad: int = 8) -> str:
    """Return an inline SVG of the trade's price path between entry and exit."""
    start = trade.entry_time
    if start is None:
        return ""
    end = trade.exit_time or timezone.now()
    entry = float(trade.entry_price)
    exit_price = float(trade.exit_price) if trade.exit_price is not None else entry

    points = []
    if trade.bot_config_id:
        rows = (
            SignalLog.objects.filter(
                bot_config_id=trade.bot_config_id,
                timestamp__gt=start,
                timestamp__lt=end,
            )
            .order_by("timestamp")
            .values_list("timestamp", "price")
        )
        for ts, price in rows:
            try:
                points.append((ts, float(price)))
            except (TypeError, ValueError):
                continue

    points = [(start, entry)] + points + [(end, exit_price)]
    points.sort(key=lambda item: item[0])

    t0 = start.timestamp()
    t1 = end.timestamp()
    span = max(1.0, t1 - t0)
    xs = [min(1.0, max(0.0, (ts.timestamp() - t0) / span)) for ts, _ in points]
    prices = [price for _, price in points]
    pmin, pmax = min(prices), max(prices)
    if pmax <= pmin:
        pmax = pmin + 1.0
        pmin -= 1.0
    padding = (pmax - pmin) * 0.08
    pmin -= padding
    pmax += padding

    def x_at(fraction: float) -> float:
        return pad + fraction * (width - 2 * pad)

    def y_at(price: float) -> float:
        return height - pad - ((price - pmin) / (pmax - pmin)) * (height - 2 * pad)

    coords = [(x_at(x), y_at(p)) for x, p in zip(xs, prices)]
    path = " ".join(
        f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(coords)
    )
    area = (
        f"M{coords[0][0]:.1f},{height - pad} "
        + " ".join(f"L{x:.1f},{y:.1f}" for x, y in coords)
        + f" L{coords[-1][0]:.1f},{height - pad} Z"
    )
    color = "#34d399" if (trade.pnl or 0) >= 0 else "#f87171"
    entry_x, entry_y = coords[0]
    exit_x, exit_y = coords[-1]
    entry_line = y_at(entry)
    return (
        f'<svg viewBox="0 0 {width} {height}" class="w-full h-28" preserveAspectRatio="none" '
        f'role="img" aria-label="Trade #{trade.id} price path from entry to exit">'
        f'<path d="{area}" fill="{color}" fill-opacity="0.10"/>'
        f'<line x1="{pad}" y1="{entry_line:.1f}" x2="{width - pad}" y2="{entry_line:.1f}" '
        f'stroke="#64748b" stroke-width="1" stroke-dasharray="4 4" opacity="0.45"/>'
        f'<path d="{path}" fill="none" stroke="{color}" stroke-width="2" '
        f'stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{entry_x:.1f}" cy="{entry_y:.1f}" r="3" fill="#38bdf8"/>'
        f'<circle cx="{exit_x:.1f}" cy="{exit_y:.1f}" r="3" fill="#fb923c"/>'
        "</svg>"
    )
