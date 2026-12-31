"""Email a chart + trade summary whenever a trade is closed."""

from __future__ import annotations

import logging
from email.mime.image import MIMEImage
from typing import Any, Optional

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import Count, Q, Sum
from django.utils import timezone
from django.utils.html import escape

from trading.models import Trade
from trading.services.position_alerts import (
    _fmt_duration,
    _fmt_pnl,
    _fmt_price,
    _public_url,
    _screenshot_url,
    capture_position_screenshot,
)
from trading.strategy_catalog import strategy_for_type

logger = logging.getLogger(__name__)


def _bot_summary(bot) -> dict[str, Any]:
    closed = Trade.objects.filter(bot_config=bot, status="CLOSED", pnl__isnull=False)
    agg = closed.aggregate(
        trades=Count("id"),
        wins=Count("id", filter=Q(pnl__gt=0)),
        losses=Count("id", filter=Q(pnl__lt=0)),
        net=Sum("pnl"),
    )
    trades = int(agg.get("trades") or 0)
    wins = int(agg.get("wins") or 0)
    gross_win = float(closed.filter(pnl__gt=0).aggregate(s=Sum("pnl")).get("s") or 0)
    gross_loss = abs(float(closed.filter(pnl__lt=0).aggregate(s=Sum("pnl")).get("s") or 0))
    return {
        "trades": trades,
        "wins": wins,
        "losses": int(agg.get("losses") or 0),
        "win_rate": round(wins / trades * 100.0, 1) if trades else 0.0,
        "net": float(agg.get("net") or 0),
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
    }


def _build_close_message(trade: Trade, public_url: str, image_cid: str):
    bot = trade.bot_config
    strategy = strategy_for_type(bot.strategy_type if trade.bot_config_id else None)
    strategy_name = strategy.name if strategy else (bot.strategy_type or "").upper()
    pnl = float(trade.pnl) if trade.pnl is not None else 0.0
    pnl_pct = float(trade.pnl_pct) if trade.pnl_pct is not None else None
    entry = float(trade.entry_price)
    exit_price = float(trade.exit_price) if trade.exit_price is not None else None
    qty = float(trade.quantity or 0)
    duration = (
        _fmt_duration(trade.exit_time - trade.entry_time)
        if trade.exit_time and trade.entry_time else "--"
    )
    result = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "BREAKEVEN")
    color = "#4ade80" if pnl >= 0 else "#f87171"
    pnl_pct_txt = f" ({pnl_pct:+.2f}%)" if pnl_pct is not None else ""
    summary = _bot_summary(bot)
    recipients = list(getattr(settings, "TRADE_CLOSE_RECIPIENTS", []) or [])
    subject = (
        f"QuantBots.co {strategy_name} Trade Closed · "
        f"{bot.symbol} {trade.side} {_fmt_pnl(pnl)}"
    )
    entry_time_txt = timezone.localtime(trade.entry_time).strftime("%Y-%m-%d %H:%M IST") if trade.entry_time else "--"
    exit_time_txt = timezone.localtime(trade.exit_time).strftime("%Y-%m-%d %H:%M IST") if trade.exit_time else "--"
    notes = (trade.notes or "").strip()
    text_body = "\n".join([
        "Trade closed",
        "",
        f"Trade: #{trade.id}",
        f"Symbol: {bot.symbol}",
        f"Side: {trade.side}",
        f"Strategy: {strategy_name}",
        f"Account: {bot.account.name if bot.account_id else 'Default'}",
        f"Result: {result} ({_fmt_pnl(pnl)}{pnl_pct_txt})",
        f"Entry: {_fmt_price(entry)} at {entry_time_txt}",
        f"Exit: {_fmt_price(exit_price)} at {exit_time_txt}",
        f"Quantity: {qty:g}",
        f"Duration: {duration}",
        f"Bot summary: {summary['trades']} closed · {summary['win_rate']}% win · net {_fmt_pnl(summary['net'])}",
        "",
        f"Chart: {public_url}",
        "",
        notes,
    ])
    pf_txt = f"{summary['profit_factor']:.2f}" if summary["profit_factor"] is not None else "--"
    html_body = (
        '<div style="font-family:Roboto,Arial,sans-serif;background:#0a0e14;color:#e2e8f0;'
        'padding:24px;max-width:920px;margin:0 auto">'
        '<div style="border-bottom:1px solid #30363d;padding-bottom:14px;margin-bottom:20px">'
        '<div style="font-size:22px;font-weight:900;color:#fff">QuantBots.co — '
        '<span style="color:#f97316">Trade Closed</span></div>'
        f'<div style="font-size:12px;color:#94a3b8;margin-top:4px">{escape(bot.symbol)} '
        f'{escape(trade.side)} · {escape(strategy_name)} · {escape(bot.interval)} · '
        f'{escape(bot.account.name if bot.account_id else "Default")}</div></div>'
        '<div style="border:1px solid #30363d;background:#0d1117;border-radius:12px;'
        'overflow:hidden;margin-bottom:18px">'
        '<div style="padding:14px 16px;border-bottom:1px solid #30363d">'
        f'<span style="font-size:20px;font-weight:900;color:{color}">{result} '
        f'{_fmt_pnl(pnl)}</span>'
        f'<span style="font-size:12px;color:#94a3b8;margin-left:8px">'
        f'{pnl_pct_txt.strip()}</span>'
        f'<span style="font-size:12px;color:#64748b;float:right">Trade #{trade.id} · '
        f'{escape(duration)}</span></div>'
        '<table style="width:100%;border-collapse:collapse;font-size:12px">'
        f'<tr><td style="padding:7px 16px;color:#94a3b8;width:32%">Entry</td>'
        f'<td style="padding:7px 16px;color:#fff"><strong>{_fmt_price(entry)}</strong> '
        f'<span style="color:#64748b">at {escape(entry_time_txt)}</span></td></tr>'
        f'<tr><td style="padding:7px 16px;color:#94a3b8;border-top:1px solid #1e293b">Exit</td>'
        f'<td style="padding:7px 16px;color:#fff;border-top:1px solid #1e293b"><strong>{_fmt_price(exit_price)}</strong> '
        f'<span style="color:#64748b">at {escape(exit_time_txt)}</span></td></tr>'
        f'<tr><td style="padding:7px 16px;color:#94a3b8;border-top:1px solid #1e293b">Quantity</td>'
        f'<td style="padding:7px 16px;color:#fff;border-top:1px solid #1e293b">{qty:g}</td></tr>'
        f'<tr><td style="padding:7px 16px;color:#94a3b8;border-top:1px solid #1e293b">Duration</td>'
        f'<td style="padding:7px 16px;color:#fff;border-top:1px solid #1e293b">{escape(duration)}</td></tr>'
        f'<tr><td style="padding:7px 16px;color:#94a3b8;border-top:1px solid #1e293b">P&amp;L</td>'
        f'<td style="padding:7px 16px;border-top:1px solid #1e293b"><strong style="color:{color}">'
        f'{_fmt_pnl(pnl)}{escape(pnl_pct_txt)}</strong></td></tr>'
        '</table></div>'
        '<div style="border:1px solid #30363d;background:#0d1117;border-radius:12px;'
        'overflow:hidden;margin-bottom:18px">'
        '<div style="padding:12px 16px;border-bottom:1px solid #30363d;font-size:12px;'
        'font-weight:700;color:#fb923c;text-transform:uppercase;letter-spacing:.08em">'
        f'Bot Summary · {escape(strategy_name)}</div>'
        '<table style="width:100%;border-collapse:collapse;font-size:12px">'
        f'<tr><td style="padding:8px 16px;color:#94a3b8">Closed trades</td>'
        f'<td style="padding:8px 16px;color:#fff;text-align:right">{summary["trades"]}</td>'
        f'<td style="padding:8px 16px;color:#94a3b8">Win rate</td>'
        f'<td style="padding:8px 16px;color:#fff;text-align:right">{summary["win_rate"]:.1f}% '
        f'({summary["wins"]}W / {summary["losses"]}L)</td></tr>'
        f'<tr><td style="padding:8px 16px;color:#94a3b8;border-top:1px solid #1e293b">Net P&amp;L</td>'
        f'<td style="padding:8px 16px;text-align:right;border-top:1px solid #1e293b;color:'
        f'{"#4ade80" if summary["net"] >= 0 else "#f87171"}">{_fmt_pnl(summary["net"])}</td>'
        f'<td style="padding:8px 16px;color:#94a3b8;border-top:1px solid #1e293b">Profit factor</td>'
        f'<td style="padding:8px 16px;color:#fff;text-align:right;border-top:1px solid #1e293b">{pf_txt}</td></tr>'
        '</table></div>'
        f'<p style="margin:14px 0"><a href="{escape(public_url)}" style="color:#fb923c">'
        'Open the live chart</a></p>'
        f'<img src="cid:{image_cid}" alt="QuantBots chart" style="max-width:100%;border:1px solid #30363d;border-radius:10px">'
        + (
            f'<div style="margin-top:16px;padding:12px 16px;border:1px solid #30363d;'
            f'background:#0d1117;border-radius:12px;font-size:12px;color:#cbd5e1">'
            f'<div style="font-weight:700;color:#fb923c;margin-bottom:4px">Exit notes</div>'
            f'{escape(notes)}</div>' if notes else ""
        )
        + '</div>'
    )
    message = EmailMultiAlternatives(
        subject,
        text_body,
        getattr(settings, "DEFAULT_FROM_EMAIL", None),
        recipients,
    )
    message.attach_alternative(html_body, "text/html")
    return message, recipients


def _build_open_message(trade: Trade, public_url: str, image_cid: str):
    bot = trade.bot_config
    strategy = strategy_for_type(bot.strategy_type if trade.bot_config_id else None)
    strategy_name = strategy.name if strategy else (bot.strategy_type or "").upper()
    entry = float(trade.entry_price)
    qty = float(trade.quantity or 0)
    stop = float(trade.stop_price) if trade.stop_price is not None else None
    target = float(trade.target_price) if trade.target_price is not None else None
    summary = _bot_summary(bot)
    recipients = list(getattr(settings, "TRADE_CLOSE_RECIPIENTS", []) or [])
    subject = (
        f"QuantBots.co {strategy_name} Trade Opened · "
        f"{bot.symbol} {trade.side} @ {_fmt_price(entry)}"
    )
    entry_time_txt = timezone.localtime(trade.entry_time).strftime("%Y-%m-%d %H:%M IST") if trade.entry_time else "--"
    duration = (
        _fmt_duration(timezone.now() - trade.entry_time)
        if trade.entry_time else "--"
    )
    notes = (trade.notes or "").strip()
    text_body = "\n".join([
        "Trade opened",
        "",
        f"Trade: #{trade.id}",
        f"Symbol: {bot.symbol}",
        f"Side: {trade.side}",
        f"Strategy: {strategy_name}",
        f"Account: {bot.account.name if bot.account_id else 'Default'}",
        f"Entry: {_fmt_price(entry)} at {entry_time_txt}",
        f"Quantity: {qty:g}",
        f"Stop: {_fmt_price(stop)}",
        f"Target: {_fmt_price(target)}",
        f"Held: {duration}",
        f"Bot summary: {summary['trades']} closed · {summary['win_rate']}% win · net {_fmt_pnl(summary['net'])}",
        "",
        f"Chart: {public_url}",
        "",
        notes,
    ])
    pf_txt = f"{summary['profit_factor']:.2f}" if summary["profit_factor"] is not None else "--"
    html_body = (
        '<div style="font-family:Roboto,Arial,sans-serif;background:#0a0e14;color:#e2e8f0;'
        'padding:24px;max-width:920px;margin:0 auto">'
        '<div style="border-bottom:1px solid #30363d;padding-bottom:14px;margin-bottom:20px">'
        '<div style="font-size:22px;font-weight:900;color:#fff">QuantBots.co — '
        '<span style="color:#f97316">Trade Opened</span></div>'
        f'<div style="font-size:12px;color:#94a3b8;margin-top:4px">{escape(bot.symbol)} '
        f'{escape(trade.side)} · {escape(strategy_name)} · {escape(bot.interval)} · '
        f'{escape(bot.account.name if bot.account_id else "Default")}</div></div>'
        '<div style="border:1px solid #30363d;background:#0d1117;border-radius:12px;'
        'overflow:hidden;margin-bottom:18px">'
        '<div style="padding:14px 16px;border-bottom:1px solid #30363d">'
        '<span style="font-size:20px;font-weight:900;color:#38bdf8">OPEN '
        f'{escape(trade.side)}</span>'
        f'<span style="font-size:12px;color:#64748b;float:right">Trade #{trade.id}</span></div>'
        '<table style="width:100%;border-collapse:collapse;font-size:12px">'
        f'<tr><td style="padding:7px 16px;color:#94a3b8;width:32%">Entry</td>'
        f'<td style="padding:7px 16px;color:#fff"><strong>{_fmt_price(entry)}</strong> '
        f'<span style="color:#64748b">at {escape(entry_time_txt)}</span></td></tr>'
        f'<tr><td style="padding:7px 16px;color:#94a3b8;border-top:1px solid #1e293b">Quantity</td>'
        f'<td style="padding:7px 16px;color:#fff;border-top:1px solid #1e293b">{qty:g}</td></tr>'
        f'<tr><td style="padding:7px 16px;color:#94a3b8;border-top:1px solid #1e293b">Stop</td>'
        f'<td style="padding:7px 16px;color:#f87171;border-top:1px solid #1e293b">{_fmt_price(stop)}</td></tr>'
        f'<tr><td style="padding:7px 16px;color:#94a3b8;border-top:1px solid #1e293b">Target</td>'
        f'<td style="padding:7px 16px;color:#4ade80;border-top:1px solid #1e293b">{_fmt_price(target)}</td></tr>'
        f'<tr><td style="padding:7px 16px;color:#94a3b8;border-top:1px solid #1e293b">Held</td>'
        f'<td style="padding:7px 16px;color:#fff;border-top:1px solid #1e293b">{escape(duration)}</td></tr>'
        '</table></div>'
        '<div style="border:1px solid #30363d;background:#0d1117;border-radius:12px;'
        'overflow:hidden;margin-bottom:18px">'
        '<div style="padding:12px 16px;border-bottom:1px solid #30363d;font-size:12px;'
        'font-weight:700;color:#fb923c;text-transform:uppercase;letter-spacing:.08em">'
        f'Bot Summary · {escape(strategy_name)}</div>'
        '<table style="width:100%;border-collapse:collapse;font-size:12px">'
        f'<tr><td style="padding:8px 16px;color:#94a3b8">Closed trades</td>'
        f'<td style="padding:8px 16px;color:#fff;text-align:right">{summary["trades"]}</td>'
        f'<td style="padding:8px 16px;color:#94a3b8">Win rate</td>'
        f'<td style="padding:8px 16px;color:#fff;text-align:right">{summary["win_rate"]:.1f}% '
        f'({summary["wins"]}W / {summary["losses"]}L)</td></tr>'
        f'<tr><td style="padding:8px 16px;color:#94a3b8;border-top:1px solid #1e293b">Net P&amp;L</td>'
        f'<td style="padding:8px 16px;text-align:right;border-top:1px solid #1e293b;color:'
        f'{"#4ade80" if summary["net"] >= 0 else "#f87171"}">{_fmt_pnl(summary["net"])}</td>'
        f'<td style="padding:8px 16px;color:#94a3b8;border-top:1px solid #1e293b">Profit factor</td>'
        f'<td style="padding:8px 16px;color:#fff;text-align:right;border-top:1px solid #1e293b">{pf_txt}</td></tr>'
        '</table></div>'
        f'<p style="margin:14px 0"><a href="{escape(public_url)}" style="color:#fb923c">'
        'Open the live chart</a></p>'
        f'<img src="cid:{image_cid}" alt="QuantBots chart" style="max-width:100%;border:1px solid #30363d;border-radius:10px">'
        + (
            f'<div style="margin-top:16px;padding:12px 16px;border:1px solid #30363d;'
            f'background:#0d1117;border-radius:12px;font-size:12px;color:#cbd5e1">'
            f'<div style="font-weight:700;color:#fb923c;margin-bottom:4px">Entry notes</div>'
            f'{escape(notes)}</div>' if notes else ""
        )
        + '</div>'
    )
    message = EmailMultiAlternatives(
        subject,
        text_body,
        getattr(settings, "DEFAULT_FROM_EMAIL", None),
        recipients,
    )
    message.attach_alternative(html_body, "text/html")
    return message, recipients


def send_trade_open_emails() -> dict[str, Any]:
    """Send a chart + summary email for every newly opened trade."""
    recipients = list(getattr(settings, "TRADE_CLOSE_RECIPIENTS", []) or [])
    if not recipients or not getattr(settings, "EMAIL_HOST", ""):
        return {"sent": 0, "reason": "email is not configured"}

    trades = (
        Trade.objects.filter(entry_email_sent_at__isnull=True)
        .select_related("bot_config", "bot_config__account")
        .order_by("entry_time")
    )
    sent = 0
    errors: list[str] = []
    for trade in trades:
        bot = trade.bot_config
        if bot is None:
            continue
        screenshot_url = _screenshot_url(trade)
        public_url = _public_url(trade)
        if not screenshot_url or not public_url:
            continue
        try:
            png = capture_position_screenshot(screenshot_url)
            cid = f"trade-open-{trade.id}@quantbots.co"
            message, recipients = _build_open_message(trade, public_url, cid)
            image = MIMEImage(png, _subtype="png")
            image.add_header("Content-ID", f"<{cid}>")
            image.add_header(
                "Content-Disposition",
                "inline",
                filename=f"{bot.symbol.lower()}-trade-{trade.id}-open.png",
            )
            message.attach(image)
            count = message.send()
            if count:
                trade.entry_email_sent_at = timezone.now()
                trade.save(update_fields=["entry_email_sent_at"])
                sent += 1
        except Exception as exc:  # pragma: no cover - defensive for background jobs
            logger.exception("Trade-open email failed for trade #%s", trade.id)
            errors.append(f"trade #{trade.id}: {exc}")

    return {"sent": sent, "errors": errors}


def send_trade_close_emails() -> dict[str, Any]:
    """Send a chart + summary email for every newly closed trade."""
    recipients = list(getattr(settings, "TRADE_CLOSE_RECIPIENTS", []) or [])
    if not recipients or not getattr(settings, "EMAIL_HOST", ""):
        return {"sent": 0, "reason": "email is not configured"}

    trades = (
        Trade.objects.filter(
            status="CLOSED", exit_time__isnull=False, close_email_sent_at__isnull=True
        )
        .select_related("bot_config", "bot_config__account")
        .order_by("exit_time")
    )
    sent = 0
    errors: list[str] = []
    for trade in trades:
        bot = trade.bot_config
        if bot is None:
            continue
        screenshot_url = _screenshot_url(trade)
        public_url = _public_url(trade)
        if not screenshot_url or not public_url:
            continue
        try:
            png = capture_position_screenshot(screenshot_url)
            cid = f"trade-close-{trade.id}@quantbots.co"
            message, recipients = _build_close_message(trade, public_url, cid)
            image = MIMEImage(png, _subtype="png")
            image.add_header("Content-ID", f"<{cid}>")
            image.add_header(
                "Content-Disposition",
                "inline",
                filename=f"{bot.symbol.lower()}-trade-{trade.id}.png",
            )
            message.attach(image)
            count = message.send()
            if count:
                trade.close_email_sent_at = timezone.now()
                trade.save(update_fields=["close_email_sent_at"])
                sent += 1
        except Exception as exc:  # pragma: no cover - defensive for background jobs
            logger.exception("Trade-close email failed for trade #%s", trade.id)
            errors.append(f"trade #{trade.id}: {exc}")

    return {"sent": sent, "errors": errors}
