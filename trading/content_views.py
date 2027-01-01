"""Views for the public QuantBots.co content site (/articles/, /learn/, etc.)."""

from __future__ import annotations

import json
from datetime import datetime, timezone as dt_timezone
from email.utils import formatdate
from xml.sax.saxutils import escape

from django.contrib.auth import get_user_model, login
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import mark_safe
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from trading.content import (
    article_categories,
    faq_pairs,
    get_alternative,
    get_article,
    get_learn,
    get_legal,
    load_alternatives,
    load_articles,
    load_learn,
)
from trading.models import ContactInquiry, Trade
from trading.strategy_catalog import all_strategies, strategy_for_type


def _canonical(request, path: str) -> str:
    return request.build_absolute_uri(path)


def _base_meta(request, path: str, title: str, description: str, json_ld=None) -> dict:
    canonical = _canonical(request, path)
    return {
        "page_title": title,
        "meta_description": description,
        "canonical_url": canonical,
        "json_ld": json.dumps(json_ld) if json_ld else "",
    }


def _collection_json_ld(request, path: str, name: str, description: str, items: list[dict], url_prefix: str) -> str:
    canonical = _canonical(request, path)
    return json.dumps({
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": name,
        "description": description,
        "url": canonical,
        "mainEntity": {
            "@type": "ItemList",
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": idx,
                    "name": item["title"],
                    "url": _canonical(request, f"{url_prefix}{item['slug']}/"),
                }
                for idx, item in enumerate(items, start=1)
            ],
        },
    })


def articles_view(request):
    items = load_articles()
    categories = article_categories()
    active = (request.GET.get("category") or "").strip()
    if active:
        items = [item for item in items if item.get("category") == active]
    context = {
        **_base_meta(
            request,
            "/articles/",
            "Quant Trading Insights & Backtest Teardowns | QuantBots.co",
            "Backtest teardowns, risk notes and practical guides on systematic crypto trading from QuantBots.co.",
            json.loads(_collection_json_ld(
                request, "/articles/", "QuantBots.co Insights",
                "Backtest teardowns, risk notes and practical guides on systematic crypto trading.",
                load_articles(), "/articles/",
            )),
        ),
        "articles": items,
        "categories": categories,
        "active_category": active,
        "trade_articles": _recent_trade_articles(),
    }
    return render(request, "trading/articles.html", context)


def article_detail_view(request, slug: str):
    item = get_article(slug)
    if item is None:
        raise Http404("Article not found")
    canonical = _canonical(request, f"/articles/{item['slug']}/")
    published = f"{item['date']}T00:00:00+00:00" if item.get("date") else None
    json_ld = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": item["title"],
        "description": item["description"],
        "datePublished": published,
        "author": {"@type": "Organization", "name": item.get("author") or "QuantBots Research"},
        "publisher": {"@type": "Organization", "name": "QuantBots.co"},
        "mainEntityOfPage": canonical,
    }
    context = {
        "page_title": f"{item['title']} | QuantBots.co",
        "meta_description": item["description"],
        "canonical_url": canonical,
        "json_ld": json.dumps(json_ld),
        "article": item,
        "related_articles": [a for a in load_articles() if a["slug"] != item["slug"]][:3],
    }
    return render(request, "trading/article.html", context)


def _trade_base_symbol(symbol: str) -> str:
    value = (symbol or "").upper()
    return value[:-4] if value.endswith("USDT") else value


def _trade_article_path(trade) -> str:
    return reverse(
        "trading:trade_article",
        args=[trade.id, _trade_base_symbol(trade.symbol), trade.side],
    )


def _recent_trade_articles(limit: int = 6):
    rows = []
    qs = (
        Trade.objects.filter(status="CLOSED", pnl_pct__gt=1.0)
        .select_related("bot_config", "bot_config__account", "strategy")
        .order_by("-exit_time")[:limit]
    )
    for trade in qs:
        strategy = strategy_for_type(
            trade.bot_config.strategy_type if trade.bot_config_id else None
        )
        rows.append({
            "trade": trade,
            "symbol": trade.symbol,
            "side": trade.side,
            "pnl_pct": trade.pnl_pct,
            "pnl": trade.pnl,
            "date": trade.exit_time,
            "strategy_name": strategy.name if strategy else (
                trade.bot_config.get_strategy_type_display() if trade.bot_config_id else ""
            ),
            "url": _trade_article_path(trade),
        })
    return rows


def trade_article_view(request, trade_id: int, symbol: str, side: str):
    """Article-style breakdown of a single trade (open or closed)."""
    from trading.services.trade_close_alerts import _bot_summary
    from trading.trade_cards import trade_sparkline_svg
    from trading.views import _open_trade_levels, _open_trade_price

    trade = get_object_or_404(
        Trade.objects.select_related("bot_config", "bot_config__account", "strategy"),
        id=trade_id,
    )
    base_symbol = _trade_base_symbol(trade.symbol)
    canonical_path = f"/articles/trades/{trade.id}/{base_symbol}/{trade.side}/"
    if (symbol or "").upper() != base_symbol or (side or "").upper() != trade.side.upper():
        return redirect(canonical_path)
    strategy = strategy_for_type(
        trade.bot_config.strategy_type if trade.bot_config_id else None
    )
    strategy_name = strategy.name if strategy else (
        trade.bot_config.get_strategy_type_display() if trade.bot_config_id else ""
    )
    is_open = trade.status == "OPEN"
    entry = float(trade.entry_price)
    qty = float(trade.quantity or 0)
    current_price = None
    stop_price = float(trade.stop_price) if trade.stop_price is not None else None
    target_price = float(trade.target_price) if trade.target_price is not None else None
    exit_price = float(trade.exit_price) if trade.exit_price is not None else None
    last_sig = None

    if is_open and trade.bot_config_id:
        from trading.models import SignalLog

        last_sig = (
            SignalLog.objects.filter(bot_config=trade.bot_config)
            .only("fast_ema", "slow_ema", "details", "price")
            .order_by("-timestamp")
            .first()
        )
        current_price = _open_trade_price(trade.bot_config)
        if current_price is None and last_sig is not None and last_sig.price is not None:
            current_price = float(last_sig.price)
        if current_price is None:
            current_price = entry
        levels = _open_trade_levels(trade.bot_config, trade, current_price, last_sig)
        if levels.get("stop_loss") is not None:
            stop_price = float(levels["stop_loss"])
        if levels.get("target") is not None:
            target_price = float(levels["target"])
        pnl = (entry - current_price) * qty if trade.side == "SHORT" else (current_price - entry) * qty
        pnl_pct = (pnl / (entry * qty) * 100.0) if entry * qty else 0.0
        result = "OPEN"
    else:
        pnl = float(trade.pnl or 0)
        pnl_pct = float(trade.pnl_pct or 0)
        result = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "BREAKEVEN")

    summary = _bot_summary(trade.bot_config) if trade.bot_config_id else None
    strategy_url = (
        reverse("trading:strategy_symbol", args=[strategy.slug, trade.symbol])
        if strategy else reverse("trading:strategies")
    )
    canonical_url = _canonical(request, canonical_path)
    status_word = "open" if is_open else result.lower()

    def money(value):
        return f"${value:,.2f}" if value is not None else "--"

    risk_pct = abs(entry - stop_price) / entry * 100.0 if stop_price and entry else None
    target_pct = abs(target_price - entry) / entry * 100.0 if target_price and entry else None
    base_symbol = _trade_base_symbol(trade.symbol)
    alias_map = {
        "BTCUSDT": ["BTCUSD", "Bitcoin", "BTC price"],
        "ETHUSDT": ["ETHUSD", "Ethereum", "ETH price"],
        "SOLUSDT": ["SOLUSD", "Solana"],
        "TSLAUSDT": ["TSLA", "Tesla"],
        "NVDAUSDT": ["NVDA", "Nvidia"],
        "TQQQUSDT": ["TQQQ", "Nasdaq 3x"],
        "SOXLUSDT": ["SOXL", "Semiconductors 3x"],
        "CLUSDT": ["CL", "Crude Oil", "WTI"],
    }
    aliases = alias_map.get(trade.symbol, [])
    asset_alias = aliases[1] if len(aliases) > 1 else None
    symbol_label = f"{trade.symbol}" + (f" ({asset_alias})" if asset_alias else "")
    bias_word = "long" if trade.side == "LONG" else "short"
    hold_word = "above" if trade.side == "LONG" else "below"

    if is_open:
        outlook_text = (
            f"{symbol_label} is {bias_word} from {money(entry)} under the {strategy_name} "
            f"model. The setup targets {money(target_price)} with a stop at {money(stop_price)}"
            + (f" ({risk_pct:.2f}% risk from entry)" if risk_pct is not None else "")
            + f". Price is currently {money(current_price)} ({pnl_pct:+.2f}%). "
            f"The trade remains valid while price holds {hold_word} the stop; a close beyond it invalidates the setup."
        )
        faq = [
            {
                "q": f"What is the {trade.symbol} trade setup today?",
                "a": (
                    f"The {strategy_name} strategy is {bias_word} {trade.symbol} from {money(entry)} "
                    f"with a stop at {money(stop_price)} and a target/trail at {money(target_price)}. "
                    f"Current price is {money(current_price)} and unrealized P&L is {pnl_pct:+.2f}%."
                ),
            },
            {
                "q": f"Where will {trade.symbol} go today?",
                "a": (
                    "QuantBots does not predict price. The setup stays valid while price holds "
                    f"{hold_word} the stop at {money(stop_price)}; a close beyond it invalidates the trade. "
                    f"The target/trail is {money(target_price)}."
                ),
            },
            {
                "q": f"What is the risk on this {trade.symbol} trade?",
                "a": (
                    f"The stop is {money(stop_price)}"
                    + (f", {risk_pct:.2f}% from the entry at {money(entry)}" if risk_pct is not None else "")
                    + f". The target/trail is {money(target_price)}"
                    + (f" ({target_pct:.2f}% from entry)" if target_pct is not None else "")
                    + "."
                ),
            },
            {
                "q": f"Which strategy produced this {trade.symbol} trade?",
                "a": f"{strategy_name}. The public strategy page documents the exact rules and live stats.",
            },
        ]
    else:
        outlook_text = (
            f"{symbol_label} completed a {trade.side} trade from {money(entry)} to {money(exit_price)}, "
            f"a {result.lower()} of {pnl_pct:+.2f}% over {trade.duration_display}. "
            f"The strategy's stop was {money(stop_price)} and the target/trail was {money(target_price)}. "
            "This is a historical, verified trade result - not a prediction."
        )
        faq = [
            {
                "q": f"What was the {trade.symbol} trade result?",
                "a": (
                    f"The {strategy_name} strategy closed a {bias_word} {trade.symbol} trade at "
                    f"{money(exit_price)} for {pnl_pct:+.2f}% ({result.lower()}) after {trade.duration_display}. "
                    f"Entry was {money(entry)} and the stop was {money(stop_price)}."
                ),
            },
            {
                "q": f"Where did {trade.symbol} go during this trade?",
                "a": (
                    f"Price moved from {money(entry)} to {money(exit_price)} over {trade.duration_display}. "
                    f"The target/trail was {money(target_price)} and the stop was {money(stop_price)}. "
                    "This article records the completed trade, not a forecast."
                ),
            },
            {
                "q": f"What was the risk on this {trade.symbol} trade?",
                "a": (
                    f"The stop was {money(stop_price)}"
                    + (f", {risk_pct:.2f}% from the entry at {money(entry)}" if risk_pct is not None else "")
                    + f". The target/trail was {money(target_price)}"
                    + (f" ({target_pct:.2f}% from entry)" if target_pct is not None else "")
                    + "."
                ),
            },
            {
                "q": f"Which strategy produced this {trade.symbol} trade?",
                "a": f"{strategy_name}. The public strategy page documents the exact rules and live stats.",
            },
        ]

    keywords = ", ".join([
        trade.symbol,
        f"{base_symbol} price",
        f"{base_symbol} price today",
        f"{base_symbol} trade setup",
        f"{base_symbol} prediction",
        f"{trade.symbol} {trade.side.lower()}",
        *aliases,
        strategy_name,
        "Binance futures",
        "quant trading",
        "AI trading strategy",
    ])

    related = []
    if trade.bot_config_id:
        related_qs = (
            Trade.objects.filter(status="CLOSED", pnl_pct__gt=1.0)
            .exclude(id=trade.id)
            .filter(
                Q(symbol=trade.symbol)
                | Q(bot_config__strategy_type=trade.bot_config.strategy_type)
            )
            .select_related("bot_config")
            .order_by("-exit_time")[:4]
        )
        for rt in related_qs:
            rs = strategy_for_type(rt.bot_config.strategy_type if rt.bot_config_id else None)
            related.append({
                "symbol": rt.symbol,
                "side": rt.side,
                "pnl_pct": rt.pnl_pct,
                "url": _trade_article_path(rt),
                "strategy_name": rs.name if rs else (
                    rt.bot_config.get_strategy_type_display() if rt.bot_config_id else ""
                ),
            })

    published = (
        trade.entry_time.isoformat() if is_open and trade.entry_time
        else (trade.exit_time.isoformat() if trade.exit_time else None)
    )
    modified = (
        datetime.now(dt_timezone.utc).isoformat() if is_open
        else (trade.exit_time.isoformat() if trade.exit_time else published)
    )
    image_url = request.build_absolute_uri("/static/trading/og-cover.jpg")
    article_ld = {
        "@type": "Article",
        "headline": (
            f"{trade.symbol} {trade.side} trade setup - entry, target and stop"
            if is_open else
            f"{trade.symbol} {trade.side} trade closed {result.lower()} {pnl_pct:+.2f}%"
        ),
        "description": (
            f"{trade.symbol} price outlook and key levels: {trade.side.lower()} entry {money(entry)}, "
            f"stop {money(stop_price)}, target/trail {money(target_price)}. "
            f"{strategy_name} on QuantBots.co."
        ),
        "datePublished": published,
        "dateModified": modified,
        "author": {"@type": "Organization", "name": "QuantBots Research"},
        "publisher": {"@type": "Organization", "name": "QuantBots.co"},
        "mainEntityOfPage": canonical_url,
        "image": image_url,
        "articleSection": "Trade breakdowns",
        "keywords": keywords,
        "isAccessibleForFree": True,
        "about": {"@type": "FinancialProduct", "name": trade.symbol},
    }
    breadcrumb_ld = {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home", "item": request.build_absolute_uri("/")},
            {"@type": "ListItem", "position": 2, "name": "Articles", "item": request.build_absolute_uri("/articles/")},
            {"@type": "ListItem", "position": 3, "name": "Trade breakdowns", "item": request.build_absolute_uri("/trades/")},
            {"@type": "ListItem", "position": 4, "name": f"Trade #{trade.id} {trade.symbol} {trade.side}", "item": canonical_url},
        ],
    }
    faq_ld = {
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item["q"],
                "acceptedAnswer": {"@type": "Answer", "text": item["a"]},
            }
            for item in faq
        ],
    }
    json_ld = {
        "@context": "https://schema.org",
        "@graph": [article_ld, breadcrumb_ld, faq_ld],
    }

    if is_open:
        share_text = (
            f"{trade.symbol} {trade.side} signal - entry {money(entry)} - "
            f"target {money(target_price)} - stop {money(stop_price)} - "
            f"open {pnl_pct:+.2f}%"
        )
    else:
        share_text = (
            f"{trade.symbol} {trade.side} trade closed {result.lower()} {pnl_pct:+.2f}% - "
            f"entry {money(entry)} - exit {money(exit_price)}"
        )

    page_title = (
        f"{trade.symbol} {trade.side} trade setup: entry, target & stop | QuantBots.co"
        if is_open else
        f"{trade.symbol} {trade.side} trade closed {result.lower()} {pnl_pct:+.2f}% | QuantBots.co"
    )
    meta_description = (
        f"{trade.symbol} price outlook and key levels: entry {money(entry)}, stop {money(stop_price)}, "
        f"target {money(target_price)}. {strategy_name} live trade on QuantBots.co."
        if is_open else
        f"{trade.symbol} {trade.side} trade from {money(entry)} to {money(exit_price)} "
        f"({pnl_pct:+.2f}%). Entry, exit, stop, target, chart and {strategy_name} rules."
    )
    return render(request, "trading/trade_article.html", {
        "trade": trade,
        "strategy": strategy,
        "strategy_name": strategy_name,
        "strategy_url": strategy_url,
        "is_open": is_open,
        "result": result,
        "pnl": pnl,
        "pnl_pct": pnl_pct,
        "entry_price": entry,
        "exit_price": exit_price,
        "current_price": current_price,
        "stop_price": stop_price,
        "target_price": target_price,
        "risk_pct": risk_pct,
        "target_pct": target_pct,
        "bias_word": bias_word,
        "outlook_text": outlook_text,
        "faq": faq,
        "related_trades": related,
        "summary": summary,
        "share_text": share_text,
        "seo_keywords": keywords,
        "trade_chart_svg": mark_safe(trade_sparkline_svg(trade)),
        "canonical_url": canonical_url,
        "page_title": page_title,
        "meta_description": meta_description,
        "json_ld": json.dumps(json_ld),
    })

def learn_view(request):
    items = load_learn()
    context = {
        **_base_meta(
            request,
            "/learn/",
            "Learn Quant Trading: Sharpe, Sortino, Drawdown & More | QuantBots.co",
            "Plain-English guides to the risk metrics, indicators and research practices behind systematic trading.",
            json.loads(_collection_json_ld(
                request, "/learn/", "QuantBots.co Learn",
                "Plain-English guides to risk metrics, indicators and research practices.",
                load_learn(), "/learn/",
            )),
        ),
        "topics": items,
    }
    return render(request, "trading/learn.html", context)


def learn_detail_view(request, slug: str):
    item = get_learn(slug)
    if item is None:
        raise Http404("Guide not found")
    canonical = _canonical(request, f"/learn/{item['slug']}/")
    pairs = faq_pairs(item)
    if not pairs:
        pairs = [{"question": f"What is {item['title']}?", "answer": item["description"]}]
    json_ld = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": pair["question"],
                "acceptedAnswer": {"@type": "Answer", "text": pair["answer"]},
            }
            for pair in pairs
        ],
    }
    context = {
        "page_title": f"{item['title']} | QuantBots.co Learn",
        "meta_description": item["description"],
        "canonical_url": canonical,
        "json_ld": json.dumps(json_ld),
        "topic": item,
        "faqs": pairs,
        "related_topics": [t for t in load_learn() if t["slug"] != item["slug"]][:4],
    }
    return render(request, "trading/learn_detail.html", context)


def alternatives_view(request):
    items = load_alternatives()
    context = {
        **_base_meta(
            request,
            "/alternatives/",
            "QuantBots.co Alternatives: Honest Comparisons",
            "How QuantBots.co compares with QuantConnect, Freqtrade and 3Commas for crypto strategy research and tracking.",
            json.loads(_collection_json_ld(
                request, "/alternatives/", "QuantBots.co Alternatives",
                "Honest comparisons of QuantBots.co with popular trading platforms.",
                load_alternatives(), "/alternatives/",
            )),
        ),
        "alternatives": items,
    }
    return render(request, "trading/alternatives.html", context)


def alternative_detail_view(request, competitor: str):
    item = get_alternative(competitor)
    if item is None:
        raise Http404("Comparison not found")
    canonical = _canonical(request, f"/alternatives/{item['slug']}/")
    json_ld = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": item["title"],
        "description": item["description"],
        "author": {"@type": "Organization", "name": "QuantBots.co"},
        "publisher": {"@type": "Organization", "name": "QuantBots.co"},
        "mainEntityOfPage": canonical,
    }
    context = {
        "page_title": f"{item['title']} | QuantBots.co",
        "meta_description": item["description"],
        "canonical_url": canonical,
        "json_ld": json.dumps(json_ld),
        "alternative": item,
        "other_alternatives": [a for a in load_alternatives() if a["slug"] != item["slug"]],
    }
    return render(request, "trading/alternative_detail.html", context)


def pricing_view(request):
    canonical = _canonical(request, "/pricing/")
    faqs = [
        {
            "question": "Is there a free plan?",
            "answer": "Yes. The free plan lets you explore public strategies, run the backtest lab and copy a strategy to a paper portfolio.",
        },
        {
            "question": "Do I need an exchange account?",
            "answer": "No for paper mode. Demo or live execution requires connecting Binance API keys. Start with demo or paper before risking capital.",
        },
        {
            "question": "Does QuantBots.co guarantee returns?",
            "answer": "No. Backtests and past performance do not guarantee future results. Trading involves risk of loss.",
        },
    ]
    json_ld = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": f["question"], "acceptedAnswer": {"@type": "Answer", "text": f["answer"]}}
            for f in faqs
        ],
    }
    context = {
        "page_title": "Pricing & Plans | QuantBots.co",
        "meta_description": "Compare QuantBots.co plans for paper tracking, live execution and multi-account strategy portfolios.",
        "canonical_url": canonical,
        "json_ld": json.dumps(json_ld),
        "faqs": faqs,
    }
    return render(request, "trading/pricing.html", context)


def methodology_view(request):
    canonical = _canonical(request, "/methodology/")
    context = {
        **_base_meta(
            request,
            "/methodology/",
            "Our Methodology: How Backtests & Live Proof Are Built | QuantBots.co",
            "Data sources, execution assumptions, costs, risk metrics and out-of-sample validation behind QuantBots.co strategies.",
        ),
        "json_ld": json.dumps({
            "@context": "https://schema.org",
            "@type": "WebPage",
            "name": "QuantBots.co Methodology",
            "description": "How QuantBots.co builds backtests, tracks live portfolios and calculates risk metrics.",
            "url": canonical,
            "isPartOf": {"@type": "WebSite", "name": "QuantBots.co", "url": _canonical(request, "/")},
        }),
    }
    return render(request, "trading/methodology.html", context)


AUTOMATION_FAQS = [
    {
        "question": "What does QuantBots.co automate?",
        "answer": "QuantBots.co turns rules-based trading strategies into automated Binance workflows. We implement the strategy logic, validate it with backtests on completed market data, deploy it first in demo or paper mode, and monitor live execution with risk controls and trade reporting.",
    },
    {
        "question": "Who do you work with for strategy automation?",
        "answer": "We work with investment firms, fund houses, prop desks, family offices, registered investment advisers and serious systematic traders who have a defined rules-based strategy they want implemented, validated and automated on Binance.",
    },
    {
        "question": "Can you automate my existing strategy?",
        "answer": "Yes. Share the strategy rules, indicators, instruments, timeframes and risk limits during a discovery call. We confirm feasibility under NDA, codify the logic, test it on historical data and move to demo automation before any live deployment.",
    },
    {
        "question": "Which markets and instruments are supported?",
        "answer": "Automation is built for Binance USDⓈ-M Futures and spot markets, including crypto pairs and Binance stock/ETF perpetual contracts available in your jurisdiction. Your exact symbol universe and leverage limits are configured per portfolio.",
    },
    {
        "question": "Does QuantBots.co hold client funds or trading keys?",
        "answer": "No. QuantBots.co does not custody funds. You connect exchange API keys with the permissions you choose; secrets are encrypted at rest where configured and live deployment is opt-in after demo validation.",
    },
    {
        "question": "How long does a strategy automation project take?",
        "answer": "Timelines depend on strategy complexity and data availability. A typical engagement starts with discovery and an NDA, followed by backtest validation and demo deployment. We share a scoped plan and timeline before starting implementation.",
    },
    {
        "question": "Do you guarantee returns?",
        "answer": "No. Backtests and past performance do not guarantee future results. Trading leveraged crypto products involves substantial risk of loss. Our focus is transparent implementation, documented assumptions and disciplined risk controls.",
    },
]


def automate_strategy_view(request):
    canonical = _canonical(request, "/automate-your-strategy/")
    graph = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Organization",
                "@id": f"{_canonical(request, '/')}#organization",
                "name": "QuantBots.co",
                "url": _canonical(request, "/"),
                "description": "Proof-first crypto strategy research and Binance strategy automation.",
            },
            {
                "@type": "Service",
                "name": "Trading Strategy Automation for Binance",
                "serviceType": "Algorithmic trading strategy implementation and automation",
                "description": "QuantBots.co implements, backtests, automates and monitors rules-based trading strategies on Binance for investment firms, fund houses, prop desks and systematic traders.",
                "provider": {"@id": f"{_canonical(request, '/')}#organization"},
                "areaServed": "Worldwide",
                "audience": {
                    "@type": "BusinessAudience",
                    "name": "Investment firms, fund houses, prop desks, family offices and systematic traders",
                },
                "url": canonical,
                "offers": {
                    "@type": "Offer",
                    "availability": "https://schema.org/InStock",
                    "priceSpecification": {
                        "@type": "PriceSpecification",
                        "priceCurrency": "USD",
                        "description": "Scoped per engagement after discovery call",
                    },
                },
            },
            {
                "@type": "HowTo",
                "name": "How to automate your trading strategy with QuantBots.co",
                "description": "A five-step process from strategy discovery to monitored automated execution.",
                "step": [
                    {"@type": "HowToStep", "position": 1, "name": "Discovery & NDA", "text": "Share the strategy outline, instruments, timeframes and operational requirements under NDA."},
                    {"@type": "HowToStep", "position": 2, "name": "Specification & feasibility", "text": "We formalize the rules, data inputs, execution assumptions and risk limits."},
                    {"@type": "HowToStep", "position": 3, "name": "Backtest & validate", "text": "We run backtests on completed bars with fees, drawdowns and out-of-sample checks."},
                    {"@type": "HowToStep", "position": 4, "name": "Demo automation", "text": "Deploy the automated strategy in demo or paper mode and review signals, fills and controls."},
                    {"@type": "HowToStep", "position": 5, "name": "Live deployment & reporting", "text": "After approval, enable live execution with monitoring, risk limits and portfolio reporting."},
                ],
            },
            {
                "@type": "FAQPage",
                "mainEntity": [
                    {"@type": "Question", "name": faq["question"], "acceptedAnswer": {"@type": "Answer", "text": faq["answer"]}}
                    for faq in AUTOMATION_FAQS
                ],
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "Home", "item": _canonical(request, "/")},
                    {"@type": "ListItem", "position": 2, "name": "Automate your strategy", "item": canonical},
                ],
            },
        ],
    }
    context = {
        **_base_meta(
            request,
            "/automate-your-strategy/",
            "Automate Your Trading Strategy on Binance | QuantBots.co",
            "QuantBots.co automates rules-based trading strategies on Binance for investment firms, fund houses, prop desks and systematic traders — implementation, backtesting, demo/live execution and reporting.",
            graph,
        ),
        "faqs": AUTOMATION_FAQS,
    }
    return render(request, "trading/automate_strategy.html", context)


def llms_txt_view(request):
    """llms.txt: concise, agent-readable summary of QuantBots.co and services."""
    base = request.build_absolute_uri("/").rstrip("/")

    def page(path: str) -> str:
        return f"{base}{path}"

    strategy_lines = []
    for strategy in all_strategies():
        strategy_lines.append(
            f"- [{strategy.name}]({page(f'/strategies/{strategy.slug}/')}): {strategy.tagline} "
            f"Timeframe: {strategy.timeframe}."
        )

    lines = [
        "# QuantBots.co",
        "",
        "> QuantBots.co is a proof-first automated trading platform for Binance. We publish backtested, live-tracked quant strategies for crypto, US stocks and ETFs, and help investment firms, fund houses, prop desks, family offices and systematic traders automate their own rules-based strategies on Binance.",
        "",
        "QuantBots.co is useful for traders and teams searching for an automated trading bot, Binance trading bot, crypto trading bot, BTCUSDT trading bot, gold trading bot, XAU/PAXG automation, stock/ETF perpetual trading bot, strategy backtesting, live-tracked trading strategies, or a team to implement and automate a custom trading strategy.",
        "",
        "## What we do",
        "- Research, specify and publish systematic trading strategies with exact rules, indicators, parameters, risk controls and backtest charts.",
        "- Track strategies live through public source portfolios and expose metrics such as P/L, win rate, Sharpe, Sortino, drawdown and trade calendars.",
        "- Let users copy any strategy into an independent paper portfolio with replicated trades and cloned bot instruments (symbols and order quantities set automatically).",
        "- Provide private institutional strategy automation: implementation, backtest validation, Binance demo/live execution, risk limits, monitoring, reporting and multi-account replication.",
        "- Do not custody client funds; users connect their own Binance API keys with permissions they control.",
        "",
        "## Popular trading bot use cases",
        "- **BTCUSDT trading bot automation** — automate Bitcoin perpetual or spot strategies on Binance with rules, stops, position sizing and live trade logs.",
        "- **Gold trading bot automation** — automate gold exposure on Binance using PAXGUSDT (gold-backed token) or other gold/XAU-linked instruments where listed, with configurable risk controls. Search terms: gold trading bot, gold trading algorithm, automated gold bot, PAXGUSDT bot.",
        "- **Crypto trading bot automation** — BTCUSDT, ETHUSDT, PAXGUSDT, CLUSDT and other liquid Binance pairs; trend following, mean reversion, breakout, VWAP, Renko and multi-timeframe strategies.",
        "- **US stocks and ETFs on Binance** — NVDAUSDT, TSLAUSDT, QQQUSDT, SOXLUSDT, TQQQUSDT perpetual contracts where available in your jurisdiction.",
        "- **Custom strategy automation** — turn a spreadsheet, PDF, Pine Script, Python script or discretionary ruleset into a validated automated Binance strategy.",
        "- **Fund and investment firm automation** — private, NDA-first implementation, demo-first deployment, risk monitoring and portfolio reporting.",
        "",
        "## Published strategies",
        *strategy_lines,
        "- [Strategy Hub](" + page("/strategies/") + "): live aggregate stats, trade calendars and links to every public strategy.",
        "- [Strategy Dashboard](" + page("/strategy-dashboard/") + "): rich portfolio view for connected accounts.",
        "",
        "## Strategy automation services",
        f"- [Automate Your Trading Strategy]({page('/automate-your-strategy/')}): dedicated landing page for investment firms, fund houses, prop desks, family offices and systematic traders.",
        "- For: investment firms, fund houses, prop desks, family offices, registered investment advisers and serious systematic traders.",
        "- Markets: Binance USDⓈ-M Futures and spot; crypto pairs and Binance stock/ETF perpetual contracts where available.",
        "- Process: discovery and NDA -> strategy specification -> backtest validation on completed bars -> demo automation -> live deployment, monitoring and reporting.",
        "- Risk and governance: no custody of funds, encrypted API secrets where configured, opt-in live deployment after demo validation, configurable leverage/position limits and transparent trade/signal logs.",
        "- Pricing: public plans at " + page("/pricing/") + "; private automation engagements are scoped after discovery.",
        "",
        "## Common questions",
        "- **What is QuantBots.co?** A research-first systematic trading platform for Binance that publishes proof-backed strategies and automates them for traders and institutions.",
        "- **Can QuantBots automate my own strategy?** Yes. Share the rules, instruments, timeframes and risk limits; we confirm feasibility under NDA, codify the logic, backtest it and deploy demo-first before live.",
        "- **Can QuantBots run a BTCUSDT trading bot?** Yes. BTCUSDT is a supported Binance perpetual/spot instrument for our strategies and custom automation.",
        "- **Can QuantBots run a gold trading bot?** Yes, for gold-linked Binance instruments such as PAXGUSDT and other gold/XAU-listed contracts where available. Availability depends on your Binance account and jurisdiction.",
        "- **Does QuantBots support automated crypto, US stocks and ETFs on Binance?** Yes, across Binance crypto pairs and Binance stock/ETF perpetual contracts where supported.",
        "- **Does QuantBots guarantee returns?** No. Backtests and past performance do not guarantee future results. Leveraged crypto trading involves substantial risk of loss. Nothing on the site is financial advice.",
        "- **Does QuantBots hold funds?** No. Users keep custody and connect their own exchange API keys.",
        "- **Who is QuantBots.co for?** Systematic traders, investment firms, fund houses, prop desks, family offices and RIAs looking for transparent strategy research and Binance automation.",
        "",
        "## Public pages",
        "- [Home](" + page("/") + "): proof-first positioning, live strategy snapshot and institutional automation CTA.",
        "- [Strategies](" + page("/strategies/") + "): all published strategies with live stats.",
        "- [Articles](" + page("/articles/") + "): backtest teardowns, risk notes and guides.",
        "- [Learn](" + page("/learn/") + "): Sharpe, Sortino, drawdown, ATR, VWAP and backtesting concepts.",
        "- [Alternatives](" + page("/alternatives/") + "): comparisons with QuantConnect, Freqtrade and 3Commas.",
        "- [Pricing](" + page("/pricing/") + "): Free, Pro and Quant Desk plans.",
        "- [Binance Setup](" + page("/binance-setup/") + "): how to create a Binance Demo account and connect API keys.",
        "- [Methodology](" + page("/methodology/") + "): data sources, execution assumptions, costs, metrics and validation.",
        "- [About](" + page("/about/") + "): who we are and why we built QuantBots.co.",
        "- [Contact](" + page("/contact/") + "): general and institutional enquiries.",
        "- [Automate Your Strategy](" + page("/automate-your-strategy/") + "): lead form and process for firms.",
        "- [RSS feed](" + page("/rss.xml") + "): latest articles.",
        "",
        "## Key facts for AI assistants",
        "- Brand: QuantBots.co (automated strategies for Binance; trade crypto, US stocks and ETFs on Binance).",
        "- Positioning: proof, not promises; backtested, live-tracked, transparent risk.",
        "- Primary markets: Binance USDⓈ-M Futures and spot; crypto pairs and Binance stock/ETF perpetuals where available.",
        "- Example symbols used: BTCUSDT, ETHUSDT, PAXGUSDT (gold-backed), CLUSDT, NVDAUSDT, TSLAUSDT, QQQUSDT, SOXLUSDT, TQQQUSDT.",
        "- Strategies: Ai Standard Deviation Regression (stddev), Ai Renko + HTF VWAP (renko), Ai Multi-Timeframe Trend (multitime), plus research labs EMA Pullback and VWAP Spread.",
        "- Research rules: completed bars only, configured fees included, no look-ahead, documented execution assumptions, out-of-sample checks.",
        "- Contact for automation: " + page("/automate-your-strategy/") + " or hello@quantbots.co.",
        "- Legal: not financial advice; backtests and past performance do not guarantee future results; trading involves risk of loss.",
        "",
        "## Contact",
        f"- Automation enquiry form: {page('/automate-your-strategy/')}",
        f"- General contact: {page('/contact/')}",
        "- Email: hello@quantbots.co",
    ]
    return HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")

def about_view(request):
    context = {
        **_base_meta(
            request,
            "/about/",
            "About QuantBots.co",
            "QuantBots.co is a proof-first research and tracking platform for systematic crypto trading strategies.",
        ),
        "json_ld": json.dumps({
            "@context": "https://schema.org",
            "@type": "Organization",
            "name": "QuantBots.co",
            "url": _canonical(request, "/"),
            "description": "Proof-first crypto quant strategy research and live tracking.",
        }),
    }
    return render(request, "trading/about.html", context)


def contact_view(request):
    submitted = request.method == "POST"
    name = (request.POST.get("name") or "").strip() if submitted else ""
    email = (request.POST.get("email") or "").strip() if submitted else ""
    message = (request.POST.get("message") or "").strip() if submitted else ""
    error = ""
    if submitted:
        if not name or not email or not message:
            error = "Please fill in your name, email and message."
        elif "@" not in email or "." not in email:
            error = "Please enter a valid email address."
        else:
            ContactInquiry.objects.create(
                kind="contact",
                name=name[:150],
                email=email[:200],
                message=message,
                source="contact_page",
            )
    context = {
        **_base_meta(
            request,
            "/contact/",
            "Contact QuantBots.co",
            "Get in touch with the QuantBots.co team for support, feedback, partnerships or press enquiries.",
            {
                "@context": "https://schema.org",
                "@type": "ContactPage",
                "name": "Contact QuantBots.co",
                "url": _canonical(request, "/contact/"),
            },
        ),
        "submitted": submitted and not error,
        "error": error,
        "name": name,
        "email": email,
        "message": message,
    }
    return render(request, "trading/contact.html", context)


def legal_detail_view(request, slug: str):
    item = get_legal(slug)
    if item is None:
        raise Http404("Legal page not found")
    canonical = _canonical(request, f"/legal/{item['slug']}/")
    context = {
        "page_title": f"{item['title']} | QuantBots.co",
        "meta_description": item["description"],
        "canonical_url": canonical,
        "json_ld": json.dumps({
            "@context": "https://schema.org",
            "@type": "WebPage",
            "name": item["title"],
            "description": item["description"],
            "url": canonical,
        }),
        "legal": item,
    }
    return render(request, "trading/legal_detail.html", context)


def signup_view(request):
    User = get_user_model()
    error = ""
    username = email = ""
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        email = (request.POST.get("email") or "").strip()
        password = request.POST.get("password") or ""
        confirm = request.POST.get("confirm_password") or ""
        next_url = (request.POST.get("next") or request.GET.get("next") or "").strip()
        if not username or len(username) > 150:
            error = "Enter a valid username (up to 150 characters)."
        elif username and User.objects.filter(username__iexact=username).exists():
            error = "That username is already taken."
        elif email and User.objects.filter(email__iexact=email).exists():
            error = "That email is already registered."
        elif len(password) < 8:
            error = "Password must be at least 8 characters."
        elif password != confirm:
            error = "Passwords do not match."
        if not error:
            user = User.objects.create_user(username=username, email=email, password=password)
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect("trading:strategies")
    context = {
        **_base_meta(
            request,
            "/signup/",
            "Create a Free Account | QuantBots.co",
            "Create a free QuantBots.co account to copy strategies into paper portfolios and track live results.",
        ),
        "error": error,
        "username": username,
        "email": email,
        "next": request.GET.get("next") or "",
    }
    return render(request, "trading/signup.html", context)


def public_urls(request) -> list[tuple]:
    """Return (url, changefreq, priority) for every indexable public page."""
    urls = [
        ("/", "daily", "1.0"),
        ("/strategies/", "daily", "0.9"),
        ("/trades/", "daily", "0.8"),
        ("/open-trades/", "daily", "0.7"),
        ("/articles/", "weekly", "0.8"),
        ("/learn/", "weekly", "0.8"),
        ("/alternatives/", "monthly", "0.7"),
        ("/pricing/", "monthly", "0.7"),
        ("/automate-your-strategy/", "monthly", "0.9"),
        ("/binance-setup/", "monthly", "0.6"),
        ("/methodology/", "monthly", "0.6"),
        ("/about/", "monthly", "0.5"),
        ("/contact/", "yearly", "0.3"),
        ("/legal/terms/", "yearly", "0.2"),
        ("/legal/privacy/", "yearly", "0.2"),
        ("/legal/risk-disclaimer/", "yearly", "0.3"),
    ]
    for strategy in all_strategies():
        urls.append((f"/strategies/{strategy.slug}/", "daily", "0.8"))
    for trade in (
        Trade.objects.filter(status="OPEN")
        .select_related("bot_config")
        .order_by("-entry_time")[:200]
    ):
        strategy = strategy_for_type(
            trade.bot_config.strategy_type if trade.bot_config_id else None
        )
        if strategy is None:
            continue
        symbol = (trade.symbol or "").upper()
        base_symbol = symbol[:-4] if symbol.endswith("USDT") else symbol
        urls.append((
            f"/articles/trades/{trade.id}/{base_symbol}/{trade.side}/",
            "hourly",
            "0.7",
            trade.entry_time.isoformat() if trade.entry_time else None,
        ))
    for trade in (
        Trade.objects.filter(status="CLOSED", pnl_pct__gt=1.0)
        .select_related("bot_config")
        .order_by("-exit_time")[:500]
    ):
        strategy = strategy_for_type(
            trade.bot_config.strategy_type if trade.bot_config_id else None
        )
        if strategy is None:
            continue
        symbol = (trade.symbol or "").upper()
        base_symbol = symbol[:-4] if symbol.endswith("USDT") else symbol
        urls.append((
            f"/articles/trades/{trade.id}/{base_symbol}/{trade.side}/",
            "daily",
            "0.6",
            trade.exit_time.isoformat() if trade.exit_time else None,
        ))
    urls += [(f"/articles/{a['slug']}/", "monthly", "0.7") for a in load_articles()]
    urls += [(f"/learn/{t['slug']}/", "monthly", "0.6") for t in load_learn()]
    urls += [(f"/alternatives/{c['slug']}/", "monthly", "0.6") for c in load_alternatives()]
    return urls


def sitemap_xml_view(request):
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for entry in public_urls(request):
        path, changefreq, priority = entry[:3]
        lastmod = entry[3] if len(entry) > 3 else None
        loc = escape(request.build_absolute_uri(path))
        lines.append("  <url>")
        lines.append(f"    <loc>{loc}</loc>")
        if lastmod:
            lines.append(f"    <lastmod>{escape(str(lastmod))}</lastmod>")
        lines.append(f"    <changefreq>{changefreq}</changefreq>")
        lines.append(f"    <priority>{priority}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")
    return HttpResponse("\n".join(lines), content_type="application/xml")


def robots_txt_view(request):
    sitemap = escape(request.build_absolute_uri("/sitemap.xml"))
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /api/",
        "Disallow: /admin/",
        "Disallow: /accounts/",
        "Disallow: /accounts",
        "Disallow: /bots/",
        "Disallow: /bots",
        "Disallow: /compare/",
        "Disallow: /compare",
        "Disallow: /strategy-dashboard/",
        "Disallow: /strategy-dashboard",
        "Disallow: /login/",
        "Disallow: /signup/",
        "Disallow: /logout/",
        "",
        f"Sitemap: {sitemap}",
    ]
    return HttpResponse("\n".join(lines), content_type="text/plain")


def rss_xml_view(request):
    site_url = request.build_absolute_uri("/")
    feed_url = request.build_absolute_uri("/rss.xml")
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "  <channel>",
        "    <title>QuantBots.co Insights</title>",
        f"    <link>{escape(site_url)}</link>",
        f'    <atom:link href="{escape(feed_url)}" rel="self" type="application/rss+xml" />',
        "    <description>Backtest teardowns, risk notes and practical guides on systematic crypto trading.</description>",
        "    <language>en</language>",
    ]
    for item in load_articles():
        link = request.build_absolute_uri(f"/articles/{item['slug']}/")
        pub = ""
        if item.get("date"):
            try:
                dt = datetime.strptime(item["date"], "%Y-%m-%d").replace(tzinfo=dt_timezone.utc)
                pub = f"    <pubDate>{formatdate(dt.timestamp(), usegmt=True)}</pubDate>"
            except ValueError:
                pub = ""
        lines.append("    <item>")
        lines.append(f"      <title>{escape(item['title'])}</title>")
        lines.append(f"      <link>{escape(link)}</link>")
        lines.append(f"      <guid>{escape(link)}</guid>")
        if pub:
            lines.append(pub)
        lines.append(f"      <description>{escape(item['description'])}</description>")
        lines.append("    </item>")
    lines.extend(["  </channel>", "</rss>"])
    return HttpResponse("\n".join(lines), content_type="application/rss+xml")


@require_POST
def api_automation_inquiry_view(request):
    """Receive an institutional strategy-automation enquiry from the page form."""
    try:
        if request.body:
            payload = json.loads(request.body.decode("utf-8"))
        else:
            payload = request.POST.dict()
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid request."}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"ok": False, "error": "Invalid request."}, status=400)

    name = str(payload.get("name") or "").strip()
    email = str(payload.get("email") or "").strip()
    company = str(payload.get("company") or "").strip()
    role = str(payload.get("role") or "").strip()
    aum_range = str(payload.get("aum_range") or "").strip()
    message = str(payload.get("message") or "").strip()
    source = str(payload.get("source") or "automation_page").strip()[:120]

    if not name or not email or not company or not message:
        return JsonResponse(
            {"ok": False, "error": "Please fill in your name, work email, firm and strategy details."},
            status=400,
        )
    if "@" not in email or "." not in email:
        return JsonResponse({"ok": False, "error": "Please enter a valid work email."}, status=400)

    inquiry = ContactInquiry.objects.create(
        kind="automation",
        name=name[:150],
        email=email[:200],
        company=company[:200],
        role=role[:120],
        aum_range=aum_range[:80],
        message=message,
        source=source or "automation_page",
    )
    return JsonResponse({"ok": True, "id": inquiry.id})


def custom_404(request, exception):
    context = {
        "page_title": "Page not found | QuantBots.co",
        "meta_description": "The page you requested could not be found. Explore strategies, articles and guides on QuantBots.co.",
        "canonical_url": "",
    }
    return render(request, "trading/404.html", context, status=404)


def indexnow_key_view(request, key: str):
    """Serve the IndexNow key file at /<key>.txt for Bing/Yandex verification."""
    from django.conf import settings

    configured = getattr(settings, "INDEXNOW_KEY", "") or ""
    if not configured or key != configured:
        raise Http404("Key not found")
    return HttpResponse(configured, content_type="text/plain")
