"""Sitemap refresh + IndexNow submission for quick trade-article indexing."""

from __future__ import annotations

import logging
from datetime import timedelta
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from trading.models import Trade
from trading.strategy_catalog import strategy_for_type

logger = logging.getLogger(__name__)

INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
INDEXNOW_WINDOW_HOURS = 6


def _base_url() -> str:
    return (getattr(settings, "PUBLIC_SITE_URL", "") or "https://www.quantbots.co").rstrip("/")


def _trade_article_url(trade, base: str) -> str | None:
    strategy = strategy_for_type(
        trade.bot_config.strategy_type if trade.bot_config_id else None
    )
    if strategy is None:
        return None
    symbol = (trade.symbol or "").upper()
    base_symbol = symbol[:-4] if symbol.endswith("USDT") else symbol
    return f"{base}/articles/trades/{trade.id}/{base_symbol}/{trade.side}/"


def _recent_trade_urls(base: str) -> list[str]:
    since = timezone.now() - timedelta(hours=INDEXNOW_WINDOW_HOURS)
    trades = (
        Trade.objects.filter(
            Q(status="OPEN", entry_time__gte=since)
            | Q(status="CLOSED", exit_time__gte=since)
        )
        .select_related("bot_config")
        .order_by("-id")[:1000]
    )
    urls = []
    for trade in trades:
        url = _trade_article_url(trade, base)
        if url:
            urls.append(url)
    return urls


def refresh_sitemap_and_index() -> dict:
    """Warm the sitemap and push recent trade URLs to IndexNow every 6 hours."""
    base = _base_url()
    sitemap_url = f"{base}/sitemap.xml"
    result = {"sitemap": sitemap_url, "indexnow": "not configured", "urls": 0}

    try:
        resp = requests.get(sitemap_url, timeout=20)
        result["sitemap_status"] = resp.status_code
    except Exception as exc:
        logger.warning("Sitemap refresh failed: %s", exc)
        result["sitemap_status"] = None

    key = (getattr(settings, "INDEXNOW_KEY", "") or "").strip()
    if not key:
        return result

    urls = _recent_trade_urls(base)
    # Also refresh the public trade indexes when they change.
    urls.extend([f"{base}/trades/", f"{base}/open-trades/"])
    hosts = urlparse(base).netloc
    payload = {
        "host": hosts,
        "key": key,
        "keyLocation": f"{base}/{key}.txt",
        "urlList": sorted(set(urls)),
    }
    result["urls"] = len(payload["urlList"])
    try:
        resp = requests.post(INDEXNOW_ENDPOINT, json=payload, timeout=20)
        result["indexnow"] = resp.status_code
    except Exception as exc:
        logger.warning("IndexNow submission failed: %s", exc)
        result["indexnow"] = f"error: {exc}"
    return result
