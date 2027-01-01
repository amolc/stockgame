"""Aggregate performance dashboard data for a public strategy page."""

from __future__ import annotations

import math
from collections import OrderedDict
from datetime import date, timedelta

from django.db.models import Count, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from trading.models import Trade

MONTHS = 12
HIST_BINS = 21


def _pct(value: float, capital: float) -> float:
    return (value / capital * 100.0) if capital else 0.0


def _heat_color(pct: float | None) -> str:
    if pct is None:
        return "transparent"
    if pct <= -1.0:
        return "#7f1d1d"
    if pct <= -0.5:
        return "#b91c1c"
    if pct < 0:
        return "#ef4444"
    if pct < 0.5:
        return "#065f46"
    if pct < 1.0:
        return "#059669"
    return "#10b981"


def _fmt(value: float | None, digits: int = 2) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    return f"{value:,.{digits}f}"


def _money(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(value):,.0f}"


def _cumulative_svg(series: list[tuple[date, float, float]], width: int = 760, height: int = 200) -> str:
    if len(series) < 2:
        return ""
    pad = 10
    values = [cum for _, cum, _ in series]
    dds = [dd for _, _, dd in series]
    raw_min = min(0.0, min(values), min(dds))
    raw_max = max(0.0, max(values))
    raw_span = max(1e-6, raw_max - raw_min)
    vmin = raw_min - raw_span * 0.12
    vmax = raw_max + raw_span * 0.12
    span = max(1e-6, vmax - vmin)
    n = len(series)
    step = (width - 2 * pad) / max(1, n - 1)

    def x(i: int) -> float:
        return pad + i * step

    def y(value: float) -> float:
        return height - pad - ((value - vmin) / span) * (height - 2 * pad)

    line = " ".join(f"{x(i):.1f},{y(c):.1f}" for i, (_, c, _) in enumerate(series))
    zero_y = y(0)
    area = f"M{x(0):.1f},{zero_y:.1f} L" + " L".join(line.split()) + f" L{x(n-1):.1f},{zero_y:.1f} Z"
    dd_line = " ".join(f"{x(i):.1f},{y(d):.1f}" for i, (_, _, d) in enumerate(series))
    dd_area = f"M{x(0):.1f},{zero_y:.1f} L" + " L".join(dd_line.split()) + f" L{x(n-1):.1f},{zero_y:.1f} Z"

    month_labels = []
    span_days = (series[-1][0] - series[0][0]).days
    if span_days < 90:
        step = max(1, n // 4)
        for i in range(0, n, step):
            month_labels.append((i, series[i][0].strftime("%b %d")))
    else:
        last_month = None
        for i, (day, _, _) in enumerate(series):
            key = (day.year, day.month)
            if key != last_month:
                last_month = key
                month_labels.append((i, day.strftime("%b")))

    parts = [
        f'<svg viewBox="0 0 {width} {height}" class="w-full h-48" preserveAspectRatio="none" role="img" aria-label="Cumulative strategy return">',
        '<defs>'
        '<linearGradient id="perfGreenGrad" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#34d399" stop-opacity="0.42"/>'
        '<stop offset="100%" stop-color="#34d399" stop-opacity="0.02"/>'
        '</linearGradient>'
        '<linearGradient id="perfRedGrad" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#f87171" stop-opacity="0.40"/>'
        '<stop offset="100%" stop-color="#f87171" stop-opacity="0.02"/>'
        '</linearGradient>'
        '</defs>',
        f'<line x1="{pad}" y1="{zero_y:.1f}" x2="{width-pad}" y2="{zero_y:.1f}" stroke="#475569" stroke-width="1"/>',
        f'<path d="{dd_area}" fill="url(#perfRedGrad)"/>',
        f'<path d="{area}" fill="url(#perfGreenGrad)"/>',
        f'<path d="{line}" fill="none" stroke="#34d399" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round"/>',
    ]
    for i, label in month_labels:
        parts.append(
            f'<text x="{x(i):.1f}" y="{height-1}" fill="#64748b" font-size="9" '
            f'font-family="ui-monospace, monospace" text-anchor="middle">{label}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def build_strategy_performance(strategy, capital, months: int = MONTHS) -> dict | None:
    tz = timezone.get_current_timezone()
    today = timezone.localtime().date()
    start = today - timedelta(days=months * 30)
    base_capital = float(capital or 0) or 10000.0

    rows = (
        Trade.objects.filter(
            status="CLOSED",
            pnl__isnull=False,
            exit_time__isnull=False,
            bot_config__strategy_type__in=list(strategy.strategy_types),
            exit_time__date__gte=start,
        )
        .annotate(day=TruncDate("exit_time", tzinfo=tz))
        .values("day")
        .annotate(net=Sum("pnl"), count=Count("id"))
        .order_by("day")
    )
    daily: "OrderedDict[date, float]" = OrderedDict()
    for row in rows:
        day = row["day"]
        if isinstance(day, str):
            day = date.fromisoformat(day)
        daily[day] = float(row["net"] or 0)
    if not daily:
        return None

    days = list(daily.keys())
    pnls = list(daily.values())
    n = len(pnls)
    net = sum(pnls)
    returns = [p / base_capital for p in pnls]
    mean = sum(returns) / n
    variance = sum((r - mean) ** 2 for r in returns) / (n - 1) if n > 1 else 0.0
    std = math.sqrt(variance)
    downside = math.sqrt(sum(min(0.0, r) ** 2 for r in returns) / n) if n else 0.0
    annual = math.sqrt(365)
    sharpe = (mean / std * annual) if std > 0 else None
    sortino = (mean / downside * annual) if downside > 0 else None
    sharpe_se = (std / math.sqrt(n) * annual) if n > 0 and std > 0 else None
    sharpe_low = sharpe - 1.96 * sharpe_se if sharpe is not None and sharpe_se else None
    sharpe_high = sharpe + 1.96 * sharpe_se if sharpe is not None and sharpe_se else None

    # Cumulative path and drawdown from the running peak.
    cum = peak = 0.0
    max_dd = 0.0
    max_dd_day = days[0]
    series = []
    points = []
    longest_dd = 0
    current_dd_run = 0
    for day, pnl in zip(days, pnls):
        cum += pnl
        peak = max(peak, cum)
        dd = cum - peak
        if dd < max_dd:
            max_dd = dd
            max_dd_day = day
        if dd < 0:
            current_dd_run += 1
            longest_dd = max(longest_dd, current_dd_run)
        else:
            current_dd_run = 0
        cum_pct = cum / base_capital * 100.0
        dd_pct = dd / base_capital * 100.0
        series.append((day, cum_pct, dd_pct))
        points.append({
            "day": day.isoformat(),
            "cum": round(cum_pct, 3),
            "dd": round(dd_pct, 3),
            "pnl": round(pnl, 2),
        })

    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    profitable_days = len(wins)
    avg_up_day = sum(wins) / len(wins) if wins else None
    avg_down_day = sum(losses) / len(losses) if losses else 0.0
    best_day = max(pnls) if pnls else 0.0
    worst_day = min(pnls) if pnls else 0.0
    gain_to_pain = (net / abs(sum(losses))) if losses and sum(losses) != 0 else None
    max_dd_pct = max_dd / base_capital * 100.0
    current_dd_pct = series[-1][2] if series else 0.0
    recovery = (net / abs(max_dd)) if max_dd < 0 else None

    # Worst 5-session window.
    worst_5 = 0.0
    if n >= 5:
        running = sum(pnls[:5])
        worst_5 = running
        for i in range(5, n):
            running += pnls[i] - pnls[i - 5]
            worst_5 = min(worst_5, running)

    sorted_returns = sorted(returns)
    idx_5 = max(0, int(len(sorted_returns) * 0.05) - 1) if sorted_returns else 0
    bad_day = sorted_returns[idx_5] if sorted_returns else 0.0
    worst_bucket = sorted_returns[: max(1, int(len(sorted_returns) * 0.05))] if sorted_returns else []
    worst_bucket_avg = sum(worst_bucket) / len(worst_bucket) if worst_bucket else 0.0

    third = sum(((r - mean) / std) ** 3 for r in returns) if std > 0 else 0.0
    skew = (n / ((n - 1) * (n - 2))) * third if n > 2 and std > 0 else 0.0

    # Estimated trading costs from bot fee settings.
    costs = 0.0
    fee_trades = (
        Trade.objects.filter(
            status="CLOSED",
            pnl__isnull=False,
            exit_time__isnull=False,
            bot_config__strategy_type__in=list(strategy.strategy_types),
            exit_time__date__gte=start,
        )
        .select_related("bot_config")
        .only("entry_price", "quantity", "exit_price", "bot_config__fee_pct")
    )
    for trade in fee_trades:
        fee = float(trade.bot_config.fee_pct or 0)
        qty = float(trade.quantity or 0)
        entry = float(trade.entry_price or 0)
        exit_price = float(trade.exit_price or entry)
        costs += (entry * qty + exit_price * qty) * fee
    gross_pnl = net + costs
    costs_pct = (costs / gross_pnl * 100.0) if gross_pnl else None

    # Daily return heatmap (weekday rows, weeks as columns).
    week_start = days[0] - timedelta(days=days[0].weekday())
    last = days[-1]
    heat_weeks = []
    cursor = week_start
    while cursor <= last:
        week = []
        month_label = ""
        for offset in range(5):
            day = cursor + timedelta(days=offset)
            pnl = daily.get(day)
            pct = (pnl / base_capital * 100.0) if pnl is not None else None
            if offset == 0:
                month_label = day.strftime("%b") if day <= last else ""
            week.append({
                "day": day,
                "pnl": pnl,
                "pct": pct,
                "color": _heat_color(pct),
                "title": f"{day.strftime('%b %d')} · {_money(pnl)} ({pct:+.2f}%)" if pnl is not None else f"{day.strftime('%b %d')} · no trades",
            })
        heat_weeks.append({"month": month_label, "days": week})
        cursor += timedelta(days=7)
    # Keep the dashboard readable: last 26 weeks.
    heat_weeks = heat_weeks[-26:]

    # Distribution histogram.
    hmin = min(returns) * 100.0
    hmax = max(returns) * 100.0
    if hmax <= hmin:
        hmax = hmin + 1.0
    bin_size = (hmax - hmin) / HIST_BINS
    counts = [0] * HIST_BINS
    for r in returns:
        idx = min(HIST_BINS - 1, max(0, int((r * 100.0 - hmin) / bin_size)))
        counts[idx] += 1
    max_count = max(counts) or 1
    hist = []
    for i, count in enumerate(counts):
        center = hmin + (i + 0.5) * bin_size
        hist.append({
            "height": round(count / max_count * 100, 1),
            "color": "#f87171" if center < 0 else "#34d399",
            "label": f"{center:+.2f}%",
        })

    profitable_pct = profitable_days / n * 100.0 if n else 0.0
    narrative = (
        f"The account made {net/base_capital*100:+.1f}% after costs over {n} sessions. "
        f"With this much data the true Sharpe could sit anywhere from "
        f"{_fmt(sharpe_low)} to {_fmt(sharpe_high)}; the chance it is above zero is "
        f"{_fmt((0.5 * (1 + math.erf((sharpe / sharpe_se) / math.sqrt(2))) * 100) if sharpe is not None and sharpe_se else None, 0)}%. "
        f"{profitable_pct:.0f}% of days were profitable, and the average winning day was "
        f"{abs(avg_up_day/avg_down_day) if avg_up_day is not None and avg_down_day else 0:.1f}× "
        f"the size of the average losing day. The deepest fall from a high was "
        f"{abs(max_dd_pct):.2f}%; on the worst 1 in 20 day it loses {abs(bad_day*100):.2f}% "
        f"or more. The account is now {abs(current_dd_pct):.2f}% below its high."
    )

    def row(label: str, value: str, note: str = "") -> dict:
        return {"label": label, "value": value, "note": note}

    risk_rows = [
        row("Volatility, annualised", f"{std * annual * 100:.1f}%", "typical yearly swing"),
        row("Sortino ratio", _fmt(sortino), "Sharpe, counting only losses"),
        row("Profit + max drawdown", _fmt(recovery), "earned against the worst fall"),
        row("Chance Sharpe above 0", f"{((0.5 * (1 + math.erf((sharpe / sharpe_se) / math.sqrt(2))) * 100) if sharpe is not None and sharpe_se else 0):.0f}%", f"given {n} sessions of data"),
        row("Longest drawdown", f"{longest_dd} sessions", "time below a high"),
        row("Current drawdown", f"{current_dd_pct:.2f}%", "below the last high"),
        row("Average up / down day", f"{_money(avg_up_day)} / {_money(avg_down_day)}", "wins vs losses"),
        row("Best / worst day", f"{_money(best_day)} / {_money(worst_day)}", "single sessions"),
        row("Bad day, 1 in 20", f"{bad_day * 100:+.2f}%", "value at risk, 95%"),
        row("Worst 5% days", f"{worst_bucket_avg * 100:.2f}%", "average loss on those days"),
        row("Worst 5 sessions", f"{worst_5 / base_capital * 100:.2f}%", "worst run in a row"),
        row("Skew", f"{skew:+.2f}", "big losses exceed big gains" if skew < 0 else "big gains exceed big losses"),
        row("Costs", _money(costs), f"{costs_pct:.2f}% of gross P&L" if costs_pct is not None else "estimated"),
    ]

    return {
        "net": net,
        "net_pct": net / base_capital * 100.0,
        "capital": base_capital,
        "sessions": n,
        "sharpe": sharpe,
        "sharpe_low": sharpe_low,
        "sharpe_high": sharpe_high,
        "max_dd": max_dd,
        "max_dd_pct": max_dd_pct,
        "max_dd_day": max_dd_day,
        "profitable_days": profitable_days,
        "profitable_pct": profitable_pct,
        "gain_to_pain": gain_to_pain,
        "cumulative_svg": _cumulative_svg(series),
        "points": points,
        "heat_weeks": heat_weeks,
        "hist": hist,
        "hist_min": hmin,
        "hist_mid": 0.0,
        "hist_max": hmax,
        "risk_rows": risk_rows,
        "narrative": narrative,
        "current_dd_pct": current_dd_pct,
    }
