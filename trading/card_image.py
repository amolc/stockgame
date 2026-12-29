"""Render a strategy card to a shareable SVG image using live stats."""

from __future__ import annotations

import textwrap
from typing import Any, Dict, List

from django.utils.html import escape

WIDTH = 520
HEIGHT = 720
BG = "#0f141b"
CARD = "#1a202c"
BORDER = "#30363d"
TEXT = "#e2e8f0"
MUTED = "#94a3b8"
DIM = "#64748b"
GREEN = "#34d399"
RED = "#fb7185"
CYAN = "#22d3ee"
ORANGE = "#fb923c"


def _money(value: Any) -> str:
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "--"


def _num(value: Any, digits: int = 2) -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "--"


def _pl_color(value: Any) -> str:
    try:
        return GREEN if float(value) >= 0 else RED
    except (TypeError, ValueError):
        return MUTED


def render_strategy_card_svg(strategy, stats: Dict[str, Any]) -> str:
    accent = str(getattr(strategy, "accent", "") or ORANGE)
    parts: List[str] = []

    def add(svg: str) -> None:
        parts.append(svg)

    def text(x, y, value, size=11, fill=TEXT, anchor="start", family="Arial, Helvetica, sans-serif", weight="normal"):
        add(
            f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" '
            f'font-family="{family}" font-weight="{weight}">{escape(str(value))}</text>'
        )

    def rect(x, y, w, h, fill, rx=0, stroke=None, sw=1):
        extra = f' stroke="{stroke}" stroke-width="{sw}"' if stroke else ""
        add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}"{extra}/>')

    def line(x1, y1, x2, y2, color=BORDER):
        add(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="1"/>')

    add(f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">')
    rect(0, 0, WIDTH, HEIGHT, BG)
    rect(8, 8, WIDTH - 16, HEIGHT - 16, CARD, rx=14, stroke=BORDER)
    add(f'<rect x="8" y="8" width="{WIDTH - 16}" height="7" rx="3.5" fill="{accent}"/>')

    # Header
    rect(28, 30, 38, 38, f"{accent}22", rx=9, stroke=accent)
    text(47, 55, "AI", 14, accent, "middle", weight="bold")
    text(78, 48, strategy.name, 18, "#ffffff", weight="bold")
    text(78, 66, strategy.timeframe, 10, MUTED, family="'Courier New', monospace")

    add(
        '<text x="492" y="24" font-size="11" text-anchor="end" '
        'font-family="Arial, Helvetica, sans-serif" font-weight="bold">'
        '<tspan fill="#cbd5e1">Quant</tspan><tspan fill="#f97316">bots</tspan>'
        '<tspan fill="#64748b">.co</tspan></text>'
    )
    badge_text = "LIVE" if stats.get("bot_count") else "LAB"
    badge_fill = "#052e16" if stats.get("bot_count") else "#1e293b"
    badge_stroke = "#16a34a" if stats.get("bot_count") else "#475569"
    badge_color = "#4ade80" if stats.get("bot_count") else "#cbd5e1"
    rect(438, 34, 52, 18, badge_fill, rx=9, stroke=badge_stroke)
    text(464, 47, badge_text, 9, badge_color, "middle", weight="bold")

    y = 96
    for row in textwrap.wrap(strategy.tagline or "", width=68)[:2]:
        text(28, y, row, 11, MUTED)
        y += 15

    # Badges
    y += 8
    x = 28
    chips = [
        f"{stats.get('bot_count', 0)} bots · {stats.get('active_bot_count', 0)} active",
        *[str(e) for e in (stats.get("environments") or [])],
    ]
    if stats.get("open_positions"):
        chips.append(f"{stats['open_positions']} open")
    for chip in chips:
        w = 10 + len(chip) * 5.6
        rect(x, y - 12, w, 19, "#111827", rx=5, stroke=BORDER)
        text(x + w / 2, y + 1, chip, 9, MUTED, "middle", family="'Courier New', monospace")
        x += w + 6
    y += 26

    # Metrics grid (2 rows x 3)
    metrics = [
        ("ACCOUNT VALUE", _money(stats.get("account_value")), TEXT),
        ("REALISED P/L", _money(stats.get("realized")), _pl_color(stats.get("realized"))),
        ("ROI", f"{_num(stats.get('roi'))}%", _pl_color(stats.get("roi"))),
        ("SHARPE", _num(stats.get("sharpe")), TEXT),
        ("SORTINO", _num(stats.get("sortino")), TEXT),
        ("WIN RATE", f"{_num(stats.get('win_rate'), 1)}%", TEXT),
    ]
    col_x = [28, 196, 364]
    for idx, (label, value, color) in enumerate(metrics):
        cx = col_x[idx % 3]
        cy = y + (idx // 3) * 46
        text(cx + 60, cy, label, 8, ORANGE, "middle", weight="bold")
        text(cx + 60, cy + 20, value, 16, color, "middle", family="'Courier New', monospace", weight="bold")
    y += 92

    # Meta line
    text(
        28,
        y,
        f"{stats.get('trades', 0)} trades · {stats.get('wins', 0)}W/{stats.get('losses', 0)}L · "
        f"{len(stats.get('symbols') or [])} symbols · {len(stats.get('accounts') or [])} account(s)",
        9,
        MUTED,
        family="'Courier New', monospace",
    )
    y += 20

    # Calendar
    weeks = (stats.get("calendar_weeks") or [])[-24:]
    if weeks:
        text(28, y, "Trade calendar", 9, MUTED, weight="bold")
        text(120, y, f"· {stats.get('calendar_label', '')}", 9, DIM)
        y += 8
        for c, week in enumerate(weeks):
            for r, day in enumerate(week):
                rect(28 + c * 15, y + r * 15, 12, 12, day.get("color", "#161c26"), rx=2)
        y += 7 * 15 + 12

    def section(title, icon_color):
        nonlocal y
        line(28, y, WIDTH - 28, y)
        y += 18
        rect(28, y - 9, 10, 10, icon_color, rx=2)
        text(44, y, title, 10, TEXT, weight="bold")
        y += 16

    section(f"Open positions ({len(stats.get('open_positions_list') or [])})", CYAN)
    text(28, y, "SYMBOL", 8, DIM)
    text(112, y, "SIDE", 8, DIM, "middle")
    text(198, y, "ENTRY", 8, DIM, "end")
    text(286, y, "LAST", 8, DIM, "end")
    text(384, y, "P/L", 8, DIM, "end")
    text(492, y, "HELD", 8, DIM, "end")
    y += 15
    open_rows = stats.get("open_positions_list") or []
    if open_rows:
        for tr in open_rows[:3]:
            text(28, y, tr.symbol, 10, TEXT, family="'Courier New', monospace")
            text(112, y, tr.side, 10, GREEN if tr.side == "LONG" else RED, "middle", family="'Courier New', monospace")
            text(198, y, _money(tr.entry_price), 10, MUTED, "end", family="'Courier New', monospace")
            live = getattr(tr, "live_price", None)
            text(286, y, _money(live) if live is not None else "--", 10, MUTED, "end", family="'Courier New', monospace")
            pnl = getattr(tr, "unrealized_pnl", None)
            if pnl is None:
                pl_text = "--"
                pl_color = DIM
            else:
                pct = getattr(tr, "unrealized_pnl_pct", 0.0) or 0.0
                pl_text = f"{'+' if pnl >= 0 else ''}{_money(pnl)} ({pct:+.1f}%)"
                pl_color = GREEN if pnl >= 0 else RED
            text(384, y, pl_text, 9, pl_color, "end", family="'Courier New', monospace")
            text(492, y, tr.duration_display, 10, DIM, "end", family="'Courier New', monospace")
            y += 19
    else:
        text(28, y, "No open positions", 10, DIM)
        y += 19

    y += 4
    section("Last 3 closed", ORANGE)
    text(28, y, "SYMBOL", 8, DIM)
    text(105, y, "SIDE", 8, DIM, "middle")
    text(190, y, "START", 8, DIM, "end")
    text(272, y, "END", 8, DIM, "end")
    text(378, y, "P/L", 8, DIM, "end")
    text(492, y, "HELD", 8, DIM, "end")
    y += 15
    closed_rows = stats.get("recent_closed") or []
    if closed_rows:
        for tr in closed_rows[:3]:
            text(28, y, tr.symbol, 10, TEXT, family="'Courier New', monospace")
            text(105, y, tr.side, 10, GREEN if tr.side == "LONG" else RED, "middle", family="'Courier New', monospace")
            text(190, y, _money(tr.entry_price), 10, MUTED, "end", family="'Courier New', monospace")
            text(272, y, _money(tr.exit_price), 10, MUTED, "end", family="'Courier New', monospace")
            pnl = f"{'+' if float(tr.pnl or 0) >= 0 else ''}{_money(tr.pnl)}"
            text(378, y, pnl, 10, _pl_color(tr.pnl), "end", family="'Courier New', monospace")
            text(492, y, tr.duration_display, 10, DIM, "end", family="'Courier New', monospace")
            y += 19
    else:
        text(28, y, "No closed trades", 10, DIM)
        y += 19

    # Footer
    line(28, HEIGHT - 42, WIDTH - 28, HEIGHT - 42)
    text(28, HEIGHT - 24, "QuantBots.co", 9, ORANGE, weight="bold")
    text(WIDTH - 28, HEIGHT - 24, "Past performance is not a guarantee", 8, DIM, "end")
    add("</svg>")
    return "".join(parts)
