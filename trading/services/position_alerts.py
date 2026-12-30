"""Screenshot email alerts for winning open positions.

A trade becomes eligible once it has been open for at least one hour and its
unrealized P&L is positive. Each trade triggers at most one email, tracked by
``WinningPositionAlert`` so the 15-minute scan is idempotent.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal
from email.mime.image import MIMEImage
from typing import Any, Optional

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from trading.models import Trade, WinningPositionAlert
from trading.strategy_catalog import strategy_for_type

logger = logging.getLogger(__name__)

WINNING_ALERT_MIN_AGE = timedelta(hours=1)


def _fmt_price(value: Optional[float]) -> str:
    if value is None:
        return "--"
    return f"${value:,.4f}" if abs(value) < 2 else f"${value:,.2f}"


def _fmt_pnl(value: Optional[float]) -> str:
    if value is None:
        return "--"
    return f"{'+' if value >= 0 else '-'}${abs(value):,.2f}"


def _fmt_duration(delta: timedelta) -> str:
    total = max(0, int(delta.total_seconds()))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _unrealized_pnl(trade: Trade, price: Optional[float]) -> Optional[float]:
    if price is None:
        return None
    qty = float(trade.quantity or 0)
    entry = float(trade.entry_price)
    if qty <= 0:
        return None
    return (entry - price) * qty if trade.side == "SHORT" else (price - entry) * qty


def _trade_path(trade: Trade):
    strategy = strategy_for_type(trade.bot_config.strategy_type if trade.bot_config_id else None)
    if strategy is None:
        return None, None
    path = reverse("trading:strategy_symbol", args=[strategy.slug, trade.bot_config.symbol])
    return strategy, path


def _screenshot_url(trade: Trade) -> Optional[str]:
    _strategy, path = _trade_path(trade)
    if path is None:
        return None
    base = (
        getattr(settings, "SCREENSHOT_BASE_URL", "")
        or getattr(settings, "PUBLIC_SITE_URL", "")
        or "https://www.quantbots.co"
    ).rstrip("/")
    return f"{base}{path}"


def _public_url(trade: Trade) -> Optional[str]:
    _strategy, path = _trade_path(trade)
    if path is None:
        return None
    base = (getattr(settings, "PUBLIC_SITE_URL", "") or "https://www.quantbots.co").rstrip("/")
    return f"{base}{path}"


def capture_position_screenshot(url: str) -> bytes:
    """Render the stock-detail page with a headless browser and return a PNG."""
    from playwright.sync_api import sync_playwright

    channel = (getattr(settings, "SCREENSHOT_BROWSER_CHANNEL", "") or "").strip()
    with sync_playwright() as playwright:
        if channel:
            try:
                browser = playwright.chromium.launch(headless=True, channel=channel)
            except Exception:
                browser = playwright.chromium.launch(headless=True)
        else:
            try:
                browser = playwright.chromium.launch(headless=True)
            except Exception:
                # macOS/dev boxes usually have Chrome but not Playwright's
                # bundled Chromium; production can install either.
                browser = playwright.chromium.launch(headless=True, channel="chrome")
        try:
            page = browser.new_page(
                viewport={"width": 1600, "height": 1150},
                device_scale_factor=1,
            )
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)
            try:
                page.frame_locator("#replay-iframe").locator("#sim-loading").wait_for(
                    state="hidden", timeout=40000
                )
            except Exception:
                logger.debug("Replay loading overlay did not clear before timeout for %s", url)
            page.wait_for_timeout(3000)
            return page.screenshot(full_page=False)
        finally:
            browser.close()


def _current_price(bot) -> Optional[float]:
    from trading.services.strategy_report import _current_price as report_price

    return report_price(bot)


def _build_message(trade: Trade, price: float, pnl: float, public_url: str, image_cid: str):
    bot = trade.bot_config
    strategy = strategy_for_type(bot.strategy_type)
    strategy_name = strategy.name if strategy else (bot.strategy_type or "").upper()
    duration = _fmt_duration(timezone.now() - trade.entry_time)
    target = float(trade.target_price) if trade.target_price is not None else None
    recipients = list(getattr(settings, "WINNING_ALERT_RECIPIENTS", []) or [])
    subject = (
        f"QuantBots.co {strategy_name} Win alert · "
        f"{bot.symbol} {trade.side} {_fmt_pnl(pnl)} · {duration}"
    )
    text_body = "\n".join([
        "Winning open position",
        "",
        f"Symbol: {bot.symbol}",
        f"Side: {trade.side}",
        f"Strategy: {strategy_name}",
        f"Account: {bot.account.name if bot.account_id else 'Default'}",
        f"Entry: {_fmt_price(float(trade.entry_price))}",
        f"Current: {_fmt_price(price)}",
        f"Target: {_fmt_price(target)}",
        f"Duration: {duration}",
        f"Unrealized P&L: {_fmt_pnl(pnl)}",
        "",
        f"Chart: {public_url}",
    ])
    html_body = (
        '<div style="font-family:Arial,Helvetica,sans-serif;color:#0f172a;max-width:1200px">'
        '<h2 style="margin:0 0 6px">Winning open position</h2>'
        f'<p style="margin:0 0 14px;font-size:14px"><strong>{escape(bot.symbol)} {escape(trade.side)}</strong>'
        f' · {escape(strategy_name)}'
        f' · {escape(bot.interval)}'
        f' · {escape(bot.account.name if bot.account_id else "Default")}</p>'
        '<table cellpadding="6" cellspacing="0" style="border-collapse:collapse;font-size:14px">'
        f'<tr><td style="color:#64748b">Entry</td><td><strong>{_fmt_price(float(trade.entry_price))}</strong></td></tr>'
        f'<tr><td style="color:#64748b">Current</td><td><strong>{_fmt_price(price)}</strong></td></tr>'
        f'<tr><td style="color:#64748b">Target</td><td><strong>{_fmt_price(target)}</strong></td></tr>'
        f'<tr><td style="color:#64748b">Duration</td><td><strong>{duration}</strong></td></tr>'
        f'<tr><td style="color:#64748b">Unrealized P&amp;L</td><td style="color:{"#059669" if pnl >= 0 else "#dc2626"}"><strong>{_fmt_pnl(pnl)}</strong></td></tr>'
        '</table>'
        f'<p style="margin:14px 0"><a href="{escape(public_url)}">Open the live chart</a></p>'
        f'<img src="cid:{image_cid}" alt="QuantBots chart" style="max-width:100%;border:1px solid #e2e8f0;border-radius:10px">'
        '</div>'
    )
    message = EmailMultiAlternatives(
        subject,
        text_body,
        getattr(settings, "DEFAULT_FROM_EMAIL", None),
        recipients,
    )
    message.attach_alternative(html_body, "text/html")
    return message, recipients


def send_winning_position_alerts(now=None) -> dict[str, Any]:
    """Email a chart screenshot for every winning open position older than 1h."""
    recipients = list(getattr(settings, "WINNING_ALERT_RECIPIENTS", []) or [])
    if not recipients or not getattr(settings, "EMAIL_HOST", ""):
        return {"sent": 0, "reason": "email is not configured"}

    current = now or timezone.now()
    cutoff = current - WINNING_ALERT_MIN_AGE
    open_trades = (
        Trade.objects.filter(status="OPEN", entry_time__lte=cutoff)
        .select_related("bot_config", "bot_config__account")
        .order_by("entry_time")
    )
    sent = 0
    skipped = 0
    errors: list[str] = []
    for trade in open_trades:
        if WinningPositionAlert.objects.filter(trade=trade).exists():
            skipped += 1
            continue
        bot = trade.bot_config
        if bot is None or not bot.is_active:
            skipped += 1
            continue
        price = _current_price(bot)
        pnl = _unrealized_pnl(trade, price)
        if pnl is None or pnl <= 0:
            continue
        screenshot_url = _screenshot_url(trade)
        public_url = _public_url(trade)
        if not screenshot_url or not public_url:
            continue
        try:
            png = capture_position_screenshot(screenshot_url)
            cid = f"winning-{trade.id}@quantbots.co"
            message, recipients = _build_message(
                trade, float(price), float(pnl), public_url, cid
            )
            image = MIMEImage(png, _subtype="png")
            image.add_header("Content-ID", f"<{cid}>")
            image.add_header(
                "Content-Disposition", "inline", filename=f"{bot.symbol.lower()}-winning.png"
            )
            message.attach(image)
            count = message.send()
            if count:
                WinningPositionAlert.objects.create(
                    trade=trade,
                    recipients=", ".join(recipients),
                    unrealized_pnl=Decimal(str(round(float(pnl), 4))),
                )
                sent += 1
        except Exception as exc:  # pragma: no cover - defensive for background jobs
            logger.exception("Winning-position alert failed for trade #%s", trade.id)
            errors.append(f"trade #{trade.id}: {exc}")

    return {"sent": sent, "skipped": skipped, "errors": errors}
