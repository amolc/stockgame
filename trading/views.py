import json
import logging
import os
import pandas as pd
import re
import sys
import time as _time
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from zoneinfo import ZoneInfo
from django.contrib.auth import authenticate, login, logout
from django.http import Http404, HttpResponse, HttpResponsePermanentRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from trading.models import (
    DEFAULT_BOT_SYMBOLS, AIAnalysisLog, AccountStrategy, AccountTrade, BotConfig, PortfolioSnapshot,
    SignalLog, Strategy, Trade, TradingAccount, WatchlistItem,
)
from trading.card_image import render_strategy_card_svg
from trading.presentation import renko_signal_detail_html, stddev_band_ladder_html
from trading.services.binance_service import BinanceService
from trading.services.heikin_ashi import to_heikin_ashi
from trading.services.strategy_service import StrategyService
from trading.strategy_catalog import all_strategies, get_strategy, strategy_for_type, strategy_slug_for_type
from trading.services.strategy_sync import create_portfolio_from_strategy
from trading.tasks import run_all_active_bots

logger = logging.getLogger(__name__)

EXIT_TREND_GATE_CHOICES = (
    (0, "Off"),
    (1, "Slope Flip"),
    (2, "Slope Decay"),
    (3, "Below Min"),
    (4, "Losers Only"),
    (5, "VWAP Exit Off"),
)


def _signal_visual_html(sig):
    """Strategy-specific visual for a SignalLog, or None for other strategies."""
    bot = getattr(sig, "bot_config", None)
    strat = getattr(bot, "strategy_type", "") if bot is not None else ""
    if strat == "stddev":
        html = stddev_band_ladder_html(sig.price, sig.fast_ema, sig.slow_ema, sig.message)
        if html:
            return html
    if strat == "renko":
        html = renko_signal_detail_html(sig.price, getattr(sig, "details", None), sig.message)
        if html:
            return html
    return None


def _decorate_signals(signals):
    for sig in signals:
        sig.visual_html = _signal_visual_html(sig)
    return signals


def _superadmin_required(api: bool = False):
    """Require an authenticated staff/superuser session for Super Admin views and APIs."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            user = getattr(request, "user", None)
            if not user or not user.is_authenticated:
                if api:
                    return JsonResponse({"ok": False, "error": "Authentication required."}, status=401)
                return redirect(f"/login/?next={request.get_full_path()}")
            if not (user.is_staff or user.is_superuser):
                if api:
                    return JsonResponse({"ok": False, "error": "Super Admin privileges required."}, status=403)
                return redirect("/login/")
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


def _parse_json_or_post(request) -> dict:
    if request.body:
        return json.loads(request.body.decode("utf-8"))
    return request.POST.dict()


def _parse_bool(val, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("true", "1", "yes", "on")


def _resolve_account_id(request):
    raw = (request.GET.get("account") or "").strip()
    if not raw or raw.lower() == "all":
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _static_asset_version(relative_path: str) -> int:
    """Return a cache-busting version for a local static asset (file mtime)."""
    from django.contrib.staticfiles import finders

    path = finders.find(relative_path)
    if not path:
        return int(_time.time())
    try:
        return int(os.path.getmtime(path))
    except OSError:
        return int(_time.time())


_SESSION_OPEN_CACHE: dict = {}
_SESSION_OPEN_IST = ZoneInfo("Asia/Kolkata")
_SESSION_OPEN_HOUR = 6


def _session_open_reference() -> datetime:
    """Return the most recent 06:00 IST reference point (today, or yesterday before 6am)."""
    now = datetime.now(_SESSION_OPEN_IST)
    ref = now.replace(hour=_SESSION_OPEN_HOUR, minute=0, second=0, microsecond=0)
    if now < ref:
        ref -= timedelta(days=1)
    return ref


def _session_open_price(binance, env_key, symbol: str):
    """Price at the 06:00 IST session open, cached per symbol per day (REST, light call)."""
    sym = (symbol or "").upper()
    if not sym:
        return None
    ref = _session_open_reference()
    key = (env_key, sym, ref.date().isoformat())
    cached = _SESSION_OPEN_CACHE.get(key)
    if cached is not None and (cached[0] is not None or _time.monotonic() - cached[1] < 120):
        return cached[0]
    start_ms = int(ref.timestamp() * 1000)
    price = None
    market = env_key[2] if isinstance(env_key, tuple) and len(env_key) > 2 else "futures"
    try:
        client = _public_client(market)
        if client.is_futures:
            raw = client.client.futures_klines(symbol=sym, interval="1m", startTime=start_ms, limit=1)
        else:
            raw = client.client.get_klines(symbol=sym, interval="1m", startTime=start_ms, limit=1)
        if raw:
            price = float(raw[0][1])
    except Exception:
        try:
            if binance.is_futures:
                raw = binance.client.futures_klines(symbol=sym, interval="1m", startTime=start_ms, limit=1)
            else:
                raw = binance.client.get_klines(symbol=sym, interval="1m", startTime=start_ms, limit=1)
            if raw:
                price = float(raw[0][1])
        except Exception:
            price = None
    _SESSION_OPEN_CACHE[key] = (price, _time.monotonic())
    return price


_PUBLIC_CLIENTS: dict = {}
_WATCHLIST_QUOTE_CACHE: dict = {}
_WATCHLIST_QUOTE_TTL = 10.0


def _public_client(market: str = "futures") -> BinanceService:
    m = (market or "futures").lower()
    if m not in ("futures", "spot"):
        m = "futures"
    if m not in _PUBLIC_CLIENTS:
        _PUBLIC_CLIENTS[m] = BinanceService(
            allow_env_credentials=False, demo=False, testnet=False, market=m
        )
    return _PUBLIC_CLIENTS[m]


def _normalize_watch_symbol(raw) -> str:
    sym = re.sub(r"[^A-Za-z0-9]", "", str(raw or "")).upper()
    if not sym:
        return ""
    if sym.isalpha() and not sym.endswith(("USDT", "USDC", "BUSD")):
        sym += "USDT"
    return sym[:20]


def _watchlist_quote(symbol: str, market: str = "futures") -> dict:
    """24h ticker quote for one watchlist symbol, lightly cached to avoid rate limits."""
    sym = (symbol or "").upper()
    key = (market, sym)
    now = _time.monotonic()
    cached = _WATCHLIST_QUOTE_CACHE.get(key)
    if cached and now - cached["at"] < _WATCHLIST_QUOTE_TTL:
        return dict(cached["quote"])

    quote = {"symbol": sym, "ok": False, "error": "Unknown symbol"}
    try:
        client = _public_client(market)
        ticker = (
            client.client.futures_ticker(symbol=sym)
            if client.is_futures
            else client.client.get_ticker(symbol=sym)
        )
        quote = {
            "symbol": sym,
            "ok": True,
            "price": float(ticker["lastPrice"]),
            "high": float(ticker["highPrice"]),
            "low": float(ticker["lowPrice"]),
            "change_pct": float(ticker["priceChangePercent"]),
        }
    except Exception as exc:
        quote = {"symbol": sym, "ok": False, "error": str(exc)}
    _WATCHLIST_QUOTE_CACHE[key] = {"at": now, "quote": quote}
    return dict(quote)


def _compute_kpis(account_id=None, bot_id=None) -> dict:
    """Compute portfolio and trade summary metrics from the database (optionally per account or bot)."""
    bot_qs = BotConfig.objects.all()
    trade_qs = Trade.objects.filter(status='CLOSED')
    if bot_id is not None:
        bot_qs = bot_qs.filter(id=bot_id)
        trade_qs = trade_qs.filter(bot_config_id=bot_id)
    elif account_id is not None:
        bot_qs = bot_qs.filter(account_id=account_id)
        trade_qs = trade_qs.filter(bot_config__account_id=account_id)

    total_trades = trade_qs.count()
    winning_trades = trade_qs.filter(is_win=True).count()
    win_rate = (winning_trades / total_trades * 100.0) if total_trades > 0 else 0.0
    total_pnl = sum((float(t.pnl) for t in trade_qs if t.pnl is not None), 0.0)
    return {
        'active_bots': bot_qs.filter(is_active=True).count(),
        'total_bots': bot_qs.count(),
        'total_trades': total_trades,
        'winning_trades': winning_trades,
        'win_rate': round(win_rate, 1),
        'total_pnl': round(total_pnl, 2),
    }


def _calendar_window(today_local):
    """Return (aligned_start, end, label) for a trade calendar starting Dec 1."""
    base = today_local.replace(month=12, day=1)
    if base > today_local:
        base = today_local - timedelta(days=30)
    aligned = base - timedelta(days=(base.weekday() + 1) % 7)
    label = "since Dec 1" if (base.month == 12 and base.day == 1) else "last 30 days"
    return aligned, today_local, label


def _build_account_cards(accounts):
    """Build per-account metrics and GitHub-style trade calendars for dashboard cards."""
    from collections import Counter as _Counter
    from django.db.models import Count as _Count, Q as _Q, Sum as _Sum
    from django.db.models.functions import TruncDate as _TruncDate
    from trading.models import PortfolioSnapshot as _Snap

    _cal_start, _today, _cal_label = _calendar_window(timezone.localtime().date())
    _acct_ids = [a.id for a in accounts]
    attached_ids = set(
        AccountStrategy.objects.filter(account_id__in=_acct_ids).values_list('account_id', flat=True)
    ) if _acct_ids else set()
    ledger_ids = set(
        AccountTrade.objects.filter(account_id__in=_acct_ids)
        .values_list('account_id', flat=True)
        .distinct()
    ) if _acct_ids else set()
    use_ledger = {
        acct_id: (acct_id in attached_ids or acct_id in ledger_ids)
        for acct_id in _acct_ids
    }

    def _calendar_stats(queryset, key_field):
        out = {}
        for r in (
            queryset.filter(entry_time__date__gte=_cal_start)
            .annotate(day=_TruncDate('entry_time', tzinfo=timezone.get_current_timezone()))
            .values(key_field, 'day')
            .annotate(cnt=_Count('id'), wins=_Count('id', filter=_Q(status='CLOSED', pnl__gt=0)),
                      losses=_Count('id', filter=_Q(status='CLOSED', pnl__lte=0)), net=_Sum('pnl'))
        ):
            out[(r[key_field], r['day'])] = r
        return out

    _source_stats = _calendar_stats(
        Trade.objects.filter(bot_config__account_id__in=_acct_ids),
        'bot_config__account_id',
    ) if _acct_ids else {}
    _ledger_stats = _calendar_stats(
        AccountTrade.objects.filter(account_id__in=_acct_ids),
        'account_id',
    ) if _acct_ids else {}

    def _cell(cnt, net):
        if not cnt:
            return '#161c26'
        base = (244, 63, 94) if (net is not None and net < 0) else (16, 185, 129)
        a = 0.35 if cnt <= 1 else 0.55 if cnt <= 3 else 0.78 if cnt <= 6 else 1.0
        return f'rgba({base[0]},{base[1]},{base[2]},{a})'

    _label_map = {'stddev': 'Standard Deviation', 'renko': 'Renko', 'multi_timeframe': 'Multi-Timeframe', 'ema': 'EMA Pullback', 'vwap': 'VWAP Spread', 'vwap_both': 'VWAP Spread'}
    cards = []
    for acct in accounts:
        _bots = list(acct.bots.all())
        _types = _Counter((b.strategy_type or 'ema') for b in _bots)
        _st = _types.most_common(1)[0][0] if _types else 'ema'
        _strategy = strategy_for_type(_st)
        _links = list(acct.account_strategies.select_related('strategy').order_by('id'))
        _active_link = next((lnk for lnk in _links if lnk.is_active), None)
        if not _bots and _active_link is not None:
            _strategy = get_strategy(_active_link.strategy.slug) or _strategy
            _st = (_active_link.strategy.strategy_types or [_active_link.strategy.slug])[0]

        use_acct_ledger = use_ledger.get(acct.id, False)
        if use_acct_ledger:
            _realized = AccountTrade.objects.filter(
                account=acct, status='CLOSED', pnl__isnull=False
            ).aggregate(v=_Sum('pnl'))['v'] or Decimal('0')
            _open = AccountTrade.objects.filter(account=acct, status='OPEN')
        else:
            _realized = Trade.objects.filter(
                bot_config__account=acct, status='CLOSED', pnl__isnull=False
            ).aggregate(v=_Sum('pnl'))['v'] or Decimal('0')
            _open = Trade.objects.filter(bot_config__account=acct, status='OPEN')
        _open_cost = sum((t.cost or Decimal('0')) for t in _open)
        _cash = sum((b.current_cash or Decimal('0') for b in _bots), Decimal('0'))
        _capital = sum((b.initial_capital or Decimal('0') for b in _bots), Decimal('0'))
        if not _capital:
            _capital = sum((lnk.allocated_capital or Decimal('0') for lnk in _links if lnk.is_active), Decimal('0'))
        _roi = (float(_realized) / float(_capital) * 100.0) if _capital and float(_capital) != 0 else 0.0
        _snap = _Snap.objects.filter(account=acct).order_by('-as_of', '-id').first()
        _stats = _ledger_stats if use_acct_ledger else _source_stats
        _weeks, _week = [], []
        _d = _cal_start
        while _d <= _today:
            r = _stats.get((acct.id, _d))
            cnt = int(r['cnt']) if r else 0
            net = (r['net'] or Decimal('0')) if r else Decimal('0')
            _week.append({'color': _cell(cnt, net), 'title': f"{_d.strftime('%d %b')} · {cnt} trades · PnL {net:+.2f}" if cnt else f"{_d.strftime('%d %b')} · 0"})
            if len(_week) == 7:
                _weeks.append(_week); _week = []
            _d += timedelta(days=1)
        if _week:
            _weeks.append(_week)
        cards.append({
            'account': acct,
            'label': _strategy.short_name if _strategy else _label_map.get(_st, _st.replace('_', ' ').title()),
            'strategy_type': _st,
            'strategy_slug': _strategy.slug if _strategy else None,
            'account_value': _cash + _open_cost,
            'realized': _realized,
            'cash': _cash,
            'roi': _roi,
            'sharpe': float(_snap.sharpe) if _snap else None,
            'sortino': float(_snap.sortino) if _snap else None,
            'calendar_weeks': _weeks,
            'bots_count': len(_bots),
        })
    return cards


def _strategy_calendar_cell_color(cnt, net):
    if not cnt:
        return '#161c26'
    base = (244, 63, 94) if (net is not None and net < 0) else (16, 185, 129)
    if cnt <= 1:
        alpha = 0.35
    elif cnt <= 3:
        alpha = 0.55
    elif cnt <= 6:
        alpha = 0.78
    else:
        alpha = 1.0
    return f'rgba({base[0]},{base[1]},{base[2]},{alpha})'


def _strategy_calendar_weeks(cal_start, cal_end, day_stats):
    weeks, week = [], []
    day = cal_start
    while day <= cal_end:
        st = day_stats.get(day) or {}
        cnt = int(st.get('cnt') or 0)
        wins = int(st.get('wins') or 0)
        losses = int(st.get('losses') or 0)
        net = st.get('net') or Decimal('0')
        title = f"{day.strftime('%a %d %b %Y')} · {cnt} trade{'s' if cnt != 1 else ''}"
        if cnt:
            title += f" · {wins}W/{losses}L · PnL {net:+.2f}"
        week.append({
            'date': day,
            'count': cnt,
            'color': _strategy_calendar_cell_color(cnt, net),
            'title': title,
        })
        if len(week) == 7:
            weeks.append(week)
            week = []
        day += timedelta(days=1)
    if week:
        weeks.append(week)
    return weeks


def _strategy_bias_summary(trade) -> str:
    """Short human-readable reason for an open trade, taken from its entry note."""
    notes = (trade.notes or "").strip()
    if not notes:
        return ""
    first = notes.splitlines()[0]
    parts = [part.strip() for part in first.split("|")]
    keep = []
    for part in parts:
        if not part:
            continue
        if part.startswith(("Auto ", "Vol stop", "Exit plan", "TP ", "SL ")):
            continue
        if part.startswith("["):
            continue
        keep.append(part)
    return " · ".join(keep)[:160]


def _collect_strategy_stats(strategies=None):
    """Aggregate live bot, trade and snapshot metrics by public strategy.

    A public strategy may run on several accounts and an account may run
    several strategies, so everything is grouped by ``BotConfig.strategy_type``
    mapped through the public strategy catalogue.
    """
    from django.db.models import Count, Q, Sum
    from django.db.models.functions import TruncDate
    from trading.models import PortfolioSnapshot

    strategy_list = tuple(strategies) if strategies is not None else all_strategies()
    wanted_slugs = {s.slug for s in strategy_list}

    accounts = list(TradingAccount.objects.all().order_by('id'))
    accounts_by_id = {acct.id: acct for acct in accounts}
    bots = list(
        BotConfig.objects.select_related('account')
        .filter(Q(account__isnull=True) | Q(account__is_strategy_source=True))
        .order_by('account_id', 'id')
    )
    bots_by_slug = {}
    for bot in bots:
        slug = strategy_slug_for_type(bot.strategy_type)
        if slug in wanted_slugs:
            bots_by_slug.setdefault(slug, []).append(bot)

    links_by_slug = {}
    for link in (
        AccountStrategy.objects.select_related('account', 'strategy')
        .filter(account__is_strategy_source=True)
        .order_by('id')
    ):
        slug = link.strategy.slug
        if slug in wanted_slugs:
            links_by_slug.setdefault(slug, []).append(link)

    ledger_closed_by_account = {
        (row['account_id'], row['strategy__slug']): row
        for row in (
            AccountTrade.objects.filter(status='CLOSED', pnl__isnull=False)
            .values('account_id', 'strategy__slug')
            .annotate(
                trades=Count('id'),
                wins=Count('id', filter=Q(pnl__gt=0)),
                losses=Count('id', filter=Q(pnl__lte=0)),
                net=Sum('pnl'),
            )
        )
    }
    ledger_open_by_account = {
        (row['account_id'], row['strategy__slug']): row
        for row in (
            AccountTrade.objects.filter(status='OPEN')
            .values('account_id', 'strategy__slug')
            .annotate(
                count=Count('id'),
                cost=Sum('cost'),
            )
        )
    }

    closed_by_type = {
        row['bot_config__strategy_type']: row
        for row in (
            Trade.objects.filter(status='CLOSED', pnl__isnull=False)
            .values('bot_config__strategy_type')
            .annotate(
                trades=Count('id'),
                wins=Count('id', filter=Q(pnl__gt=0)),
                losses=Count('id', filter=Q(pnl__lte=0)),
                net=Sum('pnl'),
                gross_profit=Sum('pnl', filter=Q(pnl__gt=0)),
                gross_loss=Sum('pnl', filter=Q(pnl__lt=0)),
            )
        )
    }
    today = timezone.localdate()
    today_closed_by_type = {
        row['bot_config__strategy_type']: Decimal(row.get('net') or 0)
        for row in (
            Trade.objects.filter(
                status='CLOSED',
                pnl__isnull=False,
                exit_time__date=today,
            )
            .values('bot_config__strategy_type')
            .annotate(net=Sum('pnl'))
        )
    }
    bot_closed = {
        row['bot_config_id']: row
        for row in (
            Trade.objects.filter(status='CLOSED', pnl__isnull=False)
            .values('bot_config_id')
            .annotate(
                trades=Count('id'),
                wins=Count('id', filter=Q(pnl__gt=0)),
                losses=Count('id', filter=Q(pnl__lte=0)),
                net=Sum('pnl'),
            )
        )
    }

    open_trades = list(Trade.objects.filter(status='OPEN').select_related('bot_config'))
    for tr in open_trades:
        tr.bias_summary = _strategy_bias_summary(tr)
        tr.live_price = None
        tr.unrealized_pnl = None
        tr.unrealized_pnl_pct = None
        if 'test' not in sys.argv:
            try:
                market = tr.bot_config.account.market if tr.bot_config.account_id else 'futures'
                quote = _watchlist_quote(tr.symbol, market=market)
                if quote.get('ok'):
                    live_price = float(quote['price'])
                    entry = float(tr.entry_price or 0)
                    qty = float(tr.quantity or 0)
                    tr.live_price = live_price
                    if entry > 0:
                        if tr.side == 'SHORT':
                            tr.unrealized_pnl = (entry - live_price) * qty
                            tr.unrealized_pnl_pct = (entry - live_price) / entry * 100.0
                        else:
                            tr.unrealized_pnl = (live_price - entry) * qty
                            tr.unrealized_pnl_pct = (live_price - entry) / entry * 100.0
            except Exception as exc:
                logger.debug("Live quote unavailable for %s: %s", tr.symbol, exc)
    open_by_slug = {}
    open_list_by_slug = {}
    open_by_bot = {}
    for tr in open_trades:
        open_by_bot[tr.bot_config_id] = tr
        slug = strategy_slug_for_type(tr.bot_config.strategy_type)
        if slug not in wanted_slugs:
            continue
        bucket = open_by_slug.setdefault(slug, {'cost': Decimal('0'), 'count': 0})
        bucket['cost'] += Decimal(tr.cost or 0)
        bucket['count'] += 1
        open_list_by_slug.setdefault(slug, []).append(tr)

    today_local = timezone.localtime().date()
    cal_start, cal_end, cal_label = _calendar_window(today_local)
    cal_by_slug = {}
    for row in (
        Trade.objects.filter(
            entry_time__date__gte=cal_start,
            entry_time__date__lte=cal_end,
        )
        .annotate(day=TruncDate('entry_time', tzinfo=timezone.get_current_timezone()))
        .values('bot_config__strategy_type', 'day')
        .annotate(
            cnt=Count('id'),
            wins=Count('id', filter=Q(status='CLOSED', pnl__gt=0)),
            losses=Count('id', filter=Q(status='CLOSED', pnl__lte=0)),
            net=Sum('pnl'),
        )
    ):
        slug = strategy_slug_for_type(row['bot_config__strategy_type'])
        if slug not in wanted_slugs:
            continue
        cal_by_slug.setdefault(slug, {})[row['day']] = row

    snap_cache = {}

    def _snap_for(acct_id):
        if acct_id not in snap_cache:
            snap_cache[acct_id] = (
                PortfolioSnapshot.objects.filter(account_id=acct_id)
                .order_by('-as_of', '-id')
                .first()
            )
        return snap_cache[acct_id]

    stats = {}
    for strategy in strategy_list:
        s_bots = bots_by_slug.get(strategy.slug, [])
        s_bot_ids = {bot.id for bot in s_bots}

        accounts_for_strategy = []
        seen_accounts = set()
        for bot in s_bots:
            if bot.account_id and bot.account_id not in seen_accounts:
                seen_accounts.add(bot.account_id)
                accounts_for_strategy.append(accounts_by_id.get(bot.account_id) or bot.account)
        s_links = links_by_slug.get(strategy.slug, [])
        for link in s_links:
            if link.account_id and link.account_id not in seen_accounts:
                seen_accounts.add(link.account_id)
                accounts_for_strategy.append(accounts_by_id.get(link.account_id) or link.account)

        trades = wins = losses = 0
        net = Decimal('0')
        gross_profit = Decimal('0')
        gross_loss = Decimal('0')
        for strategy_type in strategy.strategy_types:
            row = closed_by_type.get(strategy_type) or {}
            trades += int(row.get('trades') or 0)
            wins += int(row.get('wins') or 0)
            losses += int(row.get('losses') or 0)
            net += Decimal(row.get('net') or 0)
            gross_profit += Decimal(row.get('gross_profit') or 0)
            gross_loss += Decimal(row.get('gross_loss') or 0)

        capital = sum((Decimal(b.initial_capital or 0) for b in s_bots), Decimal('0'))
        cash = sum((Decimal(b.current_cash or 0) for b in s_bots), Decimal('0'))
        open_bucket = open_by_slug.get(strategy.slug, {'cost': Decimal('0'), 'count': 0})
        open_cost = open_bucket['cost']

        sharpe_values, sortino_values, calmar_values = [], [], []
        for acct in accounts_for_strategy:
            snap = _snap_for(acct.id)
            if snap is not None:
                sharpe_values.append(float(snap.sharpe or 0))
                sortino_values.append(float(snap.sortino or 0))
                calmar_values.append(float(snap.calmar or 0))

        bot_rows = []
        for bot in s_bots:
            row = bot_closed.get(bot.id) or {}
            bot_rows.append({
                'bot': bot,
                'account': bot.account,
                'trades': int(row.get('trades') or 0),
                'wins': int(row.get('wins') or 0),
                'losses': int(row.get('losses') or 0),
                'realized': Decimal(row.get('net') or 0),
                'open_trade': open_by_bot.get(bot.id),
            })

        account_rows = []
        for acct in accounts_for_strategy:
            acct_bots = [b for b in s_bots if b.account_id == acct.id]
            acct_cash = sum((Decimal(b.current_cash or 0) for b in acct_bots), Decimal('0'))
            link_alloc = sum(
                (
                    Decimal(lnk.allocated_capital or 0)
                    for lnk in s_links
                    if lnk.account_id == acct.id and lnk.is_active
                ),
                Decimal('0'),
            )
            if acct_bots:
                acct_open_cost = sum(
                    (
                        Decimal(tr.cost or 0)
                        for tr in open_trades
                        if tr.bot_config_id in s_bot_ids and tr.bot_config.account_id == acct.id
                    ),
                    Decimal('0'),
                )
                acct_realized = sum(
                    (Decimal((bot_closed.get(b.id) or {}).get('net') or 0) for b in acct_bots),
                    Decimal('0'),
                )
            else:
                ledger_closed = ledger_closed_by_account.get((acct.id, strategy.slug)) or {}
                ledger_open = ledger_open_by_account.get((acct.id, strategy.slug)) or {}
                acct_realized = Decimal(ledger_closed.get('net') or 0)
                acct_open_cost = Decimal(ledger_open.get('cost') or 0)
            acct_capital = sum((Decimal(b.initial_capital or 0) for b in acct_bots), Decimal('0'))
            if not acct_capital:
                acct_capital = link_alloc
            snap = _snap_for(acct.id)
            account_rows.append({
                'account': acct,
                'bots_count': len(acct_bots),
                'active_bots': sum(1 for b in acct_bots if b.is_active),
                'account_value': acct_cash + acct_open_cost,
                'realized': acct_realized,
                'roi': (float(acct_realized) / float(acct_capital) * 100.0) if acct_capital and float(acct_capital) != 0 else 0.0,
                'sharpe': float(snap.sharpe) if snap is not None else None,
                'sortino': float(snap.sortino) if snap is not None else None,
            })

        stats[strategy.slug] = {
            'strategy': strategy,
            'slug': strategy.slug,
            'accounts': accounts_for_strategy,
            'account_rows': account_rows,
            'bots': s_bots,
            'bot_rows': bot_rows,
            'bot_count': len(s_bots),
            'active_bot_count': sum(1 for b in s_bots if b.is_active),
            'symbols': sorted({b.symbol for b in s_bots}),
            'environments': sorted({a.environment for a in accounts_for_strategy}),
            'capital': capital,
            'cash': cash,
            'open_cost': open_cost,
            'account_value': cash + open_cost,
            'realized': net,
            'roi': (float(net) / float(capital) * 100.0) if capital and float(capital) != 0 else 0.0,
            'trades': trades,
            'wins': wins,
            'losses': losses,
            'win_rate': round((wins / trades * 100.0), 1) if trades else 0.0,
            'profit_factor': round(float(gross_profit) / abs(float(gross_loss)), 2) if gross_loss and float(gross_loss) != 0 else None,
            'today_pnl': sum(
                (today_closed_by_type.get(stype, Decimal('0')) for stype in strategy.strategy_types),
                Decimal('0'),
            ),
            'today_pct': (
                float(sum((today_closed_by_type.get(stype, Decimal('0')) for stype in strategy.strategy_types), Decimal('0')))
                / float(capital) * 100.0
            ) if capital and float(capital) != 0 else 0.0,
            'open_positions': open_bucket['count'],
            'open_positions_list': sorted(
                open_list_by_slug.get(strategy.slug, []),
                key=lambda tr: tr.entry_time,
                reverse=True,
            )[:3],
            'recent_closed': list(
                Trade.objects.filter(
                    status='CLOSED',
                    pnl__isnull=False,
                    bot_config__strategy_type__in=list(strategy.strategy_types),
                )
                .select_related('bot_config')
                .order_by('-exit_time')[:3]
            ),
            'sharpe': round(sum(sharpe_values) / len(sharpe_values), 2) if sharpe_values else None,
            'sortino': round(sum(sortino_values) / len(sortino_values), 2) if sortino_values else None,
            'calmar': round(sum(calmar_values) / len(calmar_values), 2) if calmar_values else None,
            'calendar_weeks': _strategy_calendar_weeks(cal_start, cal_end, cal_by_slug.get(strategy.slug, {})),
            'calendar_label': cal_label,
        }
    return stats


@never_cache
def login_view(request):
    """Super Admin sign-in page; also serves the modal login via AJAX."""
    def wants_json() -> bool:
        return (
            request.GET.get("ajax") == "1"
            or request.headers.get("x-requested-with") == "XMLHttpRequest"
        )

    def safe_next() -> str:
        raw = request.GET.get("next") or request.POST.get("next") or "/"
        if url_has_allowed_host_and_scheme(raw, allowed_hosts={request.get_host()}):
            return raw
        return "/"

    next_url = safe_next()
    if request.user.is_authenticated:
        if wants_json():
            return JsonResponse({"ok": True, "next": next_url})
        return redirect("trading:dashboard")

    error = None
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        user = authenticate(request, username=username, password=password)
        if user is not None and user.is_active:
            login(request, user)
            if wants_json():
                return JsonResponse({"ok": True, "next": next_url})
            return redirect(next_url)
        error = "Invalid credentials."
        if wants_json():
            return JsonResponse({"ok": False, "error": error}, status=400)

    return render(request, "trading/login.html", {"error": error, "next": next_url})


def logout_view(request):
    logout(request)
    return redirect("trading:login")


def dashboard_view(request):
    """Public web dashboard rendering accounts, bots, trades, and strategy metrics."""
    account_id = _resolve_account_id(request)
    accounts = list(TradingAccount.objects.filter(is_strategy_source=True).order_by('id'))

    bot_qs = BotConfig.objects.select_related('account').order_by('account_id', 'id')
    trade_qs = Trade.objects.select_related('bot_config', 'bot_config__account').order_by('-entry_time')
    signal_qs = SignalLog.objects.select_related('bot_config', 'bot_config__account').order_by('-timestamp')

    if account_id is not None:
        bot_qs = bot_qs.filter(account_id=account_id)
        trade_qs = trade_qs.filter(bot_config__account_id=account_id)
        signal_qs = signal_qs.filter(bot_config__account_id=account_id)

    bots = list(bot_qs)
    selected_bot = None
    raw_bot_id = request.GET.get('bot_id')
    if raw_bot_id:
        try:
            req_bot_id = int(raw_bot_id)
            selected_bot = next((b for b in bots if b.id == req_bot_id), None)
        except ValueError:
            selected_bot = None

    if selected_bot is not None:
        trade_qs = trade_qs.filter(bot_config=selected_bot)
        signal_qs = signal_qs.filter(bot_config=selected_bot)

    trades = list(trade_qs[:30])
    signals = list(signal_qs[:20])
    kpis = _compute_kpis(account_id=account_id, bot_id=selected_bot.id if selected_bot else None)

    dash_cards = _build_account_cards(accounts)
    from trading.content import load_alternatives, load_articles, load_learn
    strategy_stats = _collect_strategy_stats()
    all_cards = [strategy_stats[s.slug] for s in all_strategies()]
    strategy_cards = [card for card in all_cards if card['bot_count'] > 0]
    live_account_ids = {acct.id for card in strategy_cards for acct in card['accounts']}
    articles = load_articles()
    learn_topics = load_learn()
    canonical_url = request.build_absolute_uri(reverse('trading:dashboard'))
    org_json_ld = json.dumps({
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": "QuantBots.co",
        "url": canonical_url,
        "description": "Proof-first crypto quant strategy research and live tracking.",
    })

    context = {
        'accounts': accounts,
        'dash_cards': dash_cards,
        'strategy_cards': strategy_cards,
        'total_strategies': len(strategy_cards),
        'total_live_accounts': len(live_account_ids),
        'total_trades': sum(card['trades'] for card in strategy_cards),
        'articles': articles[:3],
        'learn_topics': learn_topics[:3],
        'alternatives': load_alternatives()[:3],
        'page_title': 'QuantBots.co — Automated Strategies for Binance | Crypto, US Stocks & ETFs',
        'meta_description': 'Automated trading strategies for Binance. Trade crypto, US stocks and ETFs with backtested rules, live-tracked proof and paper portfolios.',
        'canonical_url': canonical_url,
        'json_ld': org_json_ld,
        'selected_account_id': account_id,
        'selected_bot': selected_bot,
        'selected_bot_id': selected_bot.id if selected_bot else None,
        'bots': bots,
        'trades': trades,
        'signals': signals,
        'total_trades_count': trade_qs.count(),
        'total_signals_count': signal_qs.count(),
        'active_bots_count': kpis['active_bots'],
        'total_bots_count': kpis['total_bots'],
        'total_trades': kpis['total_trades'],
        'winning_trades': kpis['winning_trades'],
        'win_rate': kpis['win_rate'],
        'total_pnl': kpis['total_pnl'],
        'interval_choices': BotConfig.INTERVAL_CHOICES,
        'strategy_choices': BotConfig.STRATEGY_CHOICES,
        'public_strategies': all_strategies(),
        'mode_choices': BotConfig.MODE_CHOICES,
        'environment_choices': TradingAccount.ENVIRONMENT_CHOICES,
        'market_choices': TradingAccount.MARKET_CHOICES,
        'default_symbols': DEFAULT_BOT_SYMBOLS,
    }
    return render(request, 'trading/home.html', context)


def strategies_view(request):
    """Public strategy hub: every public strategy with live proof aggregated
    across the accounts and bots that run it."""
    stats = _collect_strategy_stats()
    cards = [stats[s.slug] for s in all_strategies()]
    account_ids = {acct.id for card in cards for acct in card['accounts']}
    canonical_url = request.build_absolute_uri(reverse('trading:strategies'))
    structured_data = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": "QuantBots.co Strategies",
        "url": canonical_url,
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": idx,
                "name": card['strategy'].name,
                "url": request.build_absolute_uri(
                    reverse('trading:strategy_detail', args=[card['slug']])
                ),
            }
            for idx, card in enumerate(cards, start=1)
        ],
    }
    context = {
        'strategies': cards,
        'total_accounts': len(account_ids),
        'total_bots': sum(card['bot_count'] for card in cards),
        'total_trades': sum(card['trades'] for card in cards),
        'canonical_url': canonical_url,
        'meta_description': (
            "Live, backtested quant trading strategies with transparent risk metrics: "
            "Ai Standard Deviation Regression, Ai Renko + HTF VWAP, Ai Multi-Timeframe Trend and more."
        ),
        'strategies_json_ld': json.dumps(structured_data),
    }
    return render(request, 'trading/strategies.html', context)


def _open_trade_price(bot):
    """Short-lived live price for the public open-trades page."""
    if bot is None:
        return None
    from django.core.cache import cache

    market = (bot.account.market if bot.account_id else "futures") or "futures"
    key = f"open-trade-price:{market}:{(bot.symbol or '').upper()}"
    price = cache.get(key)
    if price is not None:
        return price
    try:
        client = BinanceService(
            allow_env_credentials=False, demo=False, testnet=False, market=market
        )
        price = client.get_ticker_price(bot.symbol)
    except Exception:
        try:
            price = BinanceService.for_bot(bot).get_ticker_price(bot.symbol)
        except Exception:
            price = None
    if price is not None:
        try:
            price = float(price)
            cache.set(key, price, 30)
        except (TypeError, ValueError):
            price = None
    return price


def open_trades_view(request):
    """Public list of every currently open trade."""
    from django.core.paginator import Paginator
    from django.utils.safestring import mark_safe
    from trading.trade_cards import trade_sparkline_svg

    trade_qs = (
        Trade.objects.filter(status="OPEN")
        .select_related("bot_config", "bot_config__account", "strategy")
        .order_by("-entry_time")
    )
    trades = list(trade_qs)
    for trade in trades:
        bot = trade.bot_config
        price = _open_trade_price(bot) if bot is not None else None
        if price is None and bot is not None:
            last_price = (
                SignalLog.objects.filter(bot_config=bot)
                .exclude(price__isnull=True)
                .order_by("-timestamp")
                .values_list("price", flat=True)
                .first()
            )
            price = float(last_price) if last_price is not None else float(trade.entry_price)
        if price is None:
            price = float(trade.entry_price)
        qty = float(trade.quantity or 0)
        entry = float(trade.entry_price)
        pnl = (entry - price) * qty if trade.side == "SHORT" else (price - entry) * qty
        trade.current_price = price
        trade.unrealized_pnl = round(pnl, 2)
        trade.unrealized_pct = round(pnl / (entry * qty) * 100.0, 2) if entry * qty else 0.0
        trade.price_pos = pnl >= 0
        last_sig = (
            SignalLog.objects.filter(bot_config=bot)
            .only("fast_ema", "slow_ema", "details")
            .order_by("-timestamp")
            .first()
        ) if bot is not None else None
        levels = _open_trade_levels(bot, trade, price, last_sig) if bot is not None else {}
        trade.live_target = levels.get("target")
        trade.live_stop = levels.get("stop_loss")

        strategy = strategy_for_type(
            trade.bot_config.strategy_type if trade.bot_config_id else None
        )
        trade.catalog_strategy = strategy
        trade.strategy_name = (
            strategy.name if strategy else (
                trade.bot_config.get_strategy_type_display() if trade.bot_config_id else ""
            )
        )
        if strategy:
            trade.strategy_url = reverse(
                "trading:strategy_symbol", args=[strategy.slug, trade.symbol]
            )
        elif trade.bot_config_id and trade.bot_config.account_id:
            trade.strategy_url = reverse(
                "trading:account_detail", args=[trade.bot_config.account_id]
            )
        else:
            trade.strategy_url = reverse("trading:strategies")
        trade.url_symbol = (
            trade.symbol[:-4] if (trade.symbol or "").upper().endswith("USDT")
            else (trade.symbol or "").upper()
        )
        trade.article_url = reverse(
            "trading:trade_article", args=[trade.id, trade.url_symbol, trade.side]
        )
        trade.chart_svg = mark_safe(trade_sparkline_svg(trade))
        trade.duration_text = trade.duration_display

    paginator = Paginator(trades, 12)
    page_obj = paginator.get_page(request.GET.get("page"))
    total_pnl = round(sum(t.unrealized_pnl for t in trades), 2)
    avg_pct = round(sum(t.unrealized_pct for t in trades) / len(trades), 2) if trades else 0.0
    best_pct = max((t.unrealized_pct for t in trades), default=0.0)
    worst_pct = min((t.unrealized_pct for t in trades), default=0.0)
    canonical_url = request.build_absolute_uri(reverse("trading:open_trades"))
    return render(request, "trading/open_trades.html", {
        "page_obj": page_obj,
        "stats": {
            "count": len(trades),
            "total_pnl": total_pnl,
            "avg_pct": avg_pct,
            "best_pct": best_pct,
            "worst_pct": worst_pct,
        },
        "canonical_url": canonical_url,
        "page_title": "Open Trades | QuantBots.co",
        "meta_description": (
            "Live open QuantBots.co trades with entry, current price, target, "
            "duration, unrealized P&L and the price chart."
        ),
    })


def trades_view(request):
    """Public list of closed trades that finished with more than 1% profit."""
    from django.core.paginator import Paginator
    from django.db.models import Avg, Count, Max, Sum
    from django.utils.safestring import mark_safe
    from trading.trade_cards import trade_sparkline_svg

    trade_qs = (
        Trade.objects.filter(status="CLOSED", pnl_pct__gt=1.0)
        .select_related("bot_config", "bot_config__account", "strategy")
        .order_by("-exit_time")
    )
    stats = trade_qs.aggregate(
        count=Count("id"),
        net=Sum("pnl"),
        avg_pct=Avg("pnl_pct"),
        best_pct=Max("pnl_pct"),
    )
    paginator = Paginator(trade_qs, 12)
    page_obj = paginator.get_page(request.GET.get("page"))
    for trade in page_obj:
        strategy = strategy_for_type(
            trade.bot_config.strategy_type if trade.bot_config_id else None
        )
        trade.catalog_strategy = strategy
        trade.strategy_name = (
            strategy.name if strategy else (
                trade.bot_config.get_strategy_type_display() if trade.bot_config_id else ""
            )
        )
        if strategy:
            trade.strategy_url = reverse(
                "trading:strategy_symbol", args=[strategy.slug, trade.symbol]
            )
        elif trade.bot_config_id and trade.bot_config.account_id:
            trade.strategy_url = reverse(
                "trading:account_detail", args=[trade.bot_config.account_id]
            )
        else:
            trade.strategy_url = reverse("trading:strategies")
        trade.url_symbol = (
            trade.symbol[:-4] if (trade.symbol or "").upper().endswith("USDT")
            else (trade.symbol or "").upper()
        )
        trade.article_url = reverse(
            "trading:trade_article", args=[trade.id, trade.url_symbol, trade.side]
        )
        trade.chart_svg = mark_safe(trade_sparkline_svg(trade))
        trade.duration_text = trade.duration_display

    canonical_url = request.build_absolute_uri(reverse("trading:trades"))
    return render(request, "trading/trades.html", {
        "page_obj": page_obj,
        "stats": stats,
        "canonical_url": canonical_url,
        "page_title": "Winning Trades | QuantBots.co",
        "meta_description": (
            "Closed QuantBots.co trades that finished with more than 1% profit, "
            "with entry, exit, duration, P&L and the price chart."
        ),
    })


def strategy_card_image_view(request, strategy_slug: str):
    """Return the live strategy card as a downloadable SVG image."""
    strategy = get_strategy(strategy_slug)
    if strategy is None:
        raise Http404("Strategy not found")
    stats = _collect_strategy_stats([strategy])[strategy.slug]
    response = HttpResponse(
        render_strategy_card_svg(strategy, stats),
        content_type="image/svg+xml",
    )
    response["Cache-Control"] = "public, max-age=300"
    response["Content-Disposition"] = f'inline; filename="{strategy.slug}-card.svg"'
    return response


def _trade_article_url(trade):
    """Canonical public article URL for a trade, or None if no strategy maps."""
    strategy = strategy_for_type(
        trade.bot_config.strategy_type if getattr(trade, "bot_config_id", None) else None
    )
    if strategy is None:
        return None
    symbol = (trade.symbol or "").upper()
    base_symbol = symbol[:-4] if symbol.endswith("USDT") else symbol
    return reverse("trading:trade_article", args=[trade.id, base_symbol, trade.side])


def _annotate_trade_articles(trades):
    for trade in trades:
        trade.article_url = _trade_article_url(trade)
    return trades


def _bot_kpi_stats(bot):
    """Compact per-bot KPIs shown above the executed-trades replay chart."""
    import math

    closed = list(
        Trade.objects.filter(
            bot_config=bot, exit_time__isnull=False, pnl__isnull=False
        ).order_by('exit_time')
    )
    pnls = [float(t.pnl) for t in closed]
    n = len(pnls)
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    net = sum(pnls)

    equity = peak = mdd = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        mdd = max(mdd, peak - equity)

    returns = []
    for t in closed:
        if t.pnl_pct is not None:
            returns.append(float(t.pnl_pct) / 100.0)
            continue
        entry = float(t.entry_price or 0)
        qty = float(t.quantity or 0)
        returns.append(float(t.pnl) / (entry * qty) if entry > 0 and qty > 0 else 0.0)

    mean = sum(returns) / len(returns) if returns else 0.0
    variance = (
        sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
        if len(returns) > 1 else 0.0
    )
    std = math.sqrt(variance)
    downside_var = (
        sum(min(0.0, r) ** 2 for r in returns) / len(returns) if returns else 0.0
    )
    downside_std = math.sqrt(downside_var)
    sharpe = mean / std if std > 0 else 0.0
    sortino = mean / downside_std if downside_std > 0 else (math.inf if mean > 0 else 0.0)
    profit_factor = gross_win / gross_loss if gross_loss > 0 else (math.inf if gross_win > 0 else 0.0)
    calmar = net / mdd if mdd > 0 else (math.inf if net > 0 else 0.0)

    try:
        initial = float(bot.initial_capital or 0)
    except (TypeError, ValueError):
        initial = 0.0
    net_pct = (net / initial * 100.0) if initial > 0 else None
    mdd_pct = (mdd / initial * 100.0) if initial > 0 else None
    avg = net / n if n else 0.0

    def money(value):
        return f"{'-' if value < 0 else ''}${abs(value):,.2f}"

    def ratio(value):
        if math.isinf(value):
            return '∞' if value > 0 else '—'
        return f"{value:.2f}"

    return {
        'symbol': bot.symbol,
        'net_pos': net >= 0,
        'net_fmt': money(net),
        'net_pct_fmt': f"{net_pct:+.2f}% of capital" if net_pct is not None else '—',
        'win_rate_fmt': f"{(len(wins) / n * 100.0):.1f}%" if n else '0.0%',
        'wl_fmt': f"{len(wins)}W / {len(losses)}L",
        'profit_factor_fmt': ratio(profit_factor),
        'mdd_fmt': money(-mdd),
        'mdd_pct_fmt': f"{mdd_pct:.2f}% of capital" if mdd_pct is not None else '—',
        'avg_fmt': money(avg),
        'avg_pos': avg >= 0,
        'trades_fmt': str(n),
        'calmar_fmt': ratio(calmar),
        'sharpe_fmt': ratio(sharpe),
        'sortino_fmt': ratio(sortino),
    }


def strategy_detail_view(request, strategy_slug: str, symbol: str = None):
    """Public strategy detail: spec, live results and (where available) the analysis lab."""
    strategy = get_strategy(strategy_slug)
    if strategy is None:
        raise Http404("Strategy not found")

    path_symbol = str(symbol or "").strip().upper()
    selected_bot = None
    if path_symbol:
        selected_bot = (
            BotConfig.objects.filter(
                strategy_type__in=strategy.strategy_types,
                symbol__iexact=path_symbol,
            )
            .select_related("account")
            .order_by("-is_active", "id")
            .first()
        )
        if selected_bot is None:
            raise Http404(f"No {path_symbol} bot is configured for this strategy")
    else:
        raw_bot_id = request.GET.get('bot_id')
        if raw_bot_id:
            try:
                selected_bot = BotConfig.objects.filter(
                    id=int(raw_bot_id),
                    strategy_type__in=strategy.strategy_types,
                ).first()
            except (ValueError, TypeError):
                selected_bot = None

    symbol = path_symbol or str(request.GET.get('symbol') or (selected_bot.symbol if selected_bot else 'BTCUSDT')).strip().upper()
    interval = str(request.GET.get('interval') or (selected_bot.interval if selected_bot else '5m')).strip()
    if interval not in {k for k, _ in BotConfig.INTERVAL_CHOICES}:
        interval = '5m'

    params = (selected_bot.strategy_params if selected_bot and isinstance(selected_bot.strategy_params, dict) else {})
    strategy_stats = _collect_strategy_stats((strategy,)).get(strategy.slug)
    try:
        from trading.performance import build_strategy_performance

        performance = build_strategy_performance(
            strategy, (strategy_stats or {}).get('capital') or 0
        )
    except Exception:
        performance = None
    try:
        from django.core.paginator import Paginator
        from django.db.models import Q

        week_ago = timezone.now() - timedelta(days=7)
        recent_qs = (
            Trade.objects.filter(
                bot_config__strategy_type__in=strategy.strategy_types,
                entry_time__gte=week_ago,
            )
            .select_related("bot_config", "bot_config__account", "strategy")
            .order_by("-entry_time")
        )
        recent_trades_q = (request.GET.get("q") or "").strip()
        if recent_trades_q:
            recent_qs = recent_qs.filter(
                Q(symbol__icontains=recent_trades_q)
                | Q(notes__icontains=recent_trades_q)
                | Q(side__icontains=recent_trades_q)
                | Q(bot_config__name__icontains=recent_trades_q)
                | Q(bot_config__account__name__icontains=recent_trades_q)
            )
        recent_trades_total = recent_qs.count()
        recent_trades_page = Paginator(recent_qs, 15).get_page(request.GET.get("page"))
        for trade in recent_trades_page.object_list:
            trade.article_url = _trade_article_url(trade)
    except Exception:
        recent_trades_page = None
        recent_trades_q = ""
        recent_trades_total = 0
    canonical_url = request.build_absolute_uri(
        reverse('trading:strategy_detail', args=[strategy.slug])
    )
    structured_data = {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": strategy.name,
        "applicationCategory": "FinanceApplication",
        "operatingSystem": "Web",
        "description": strategy.description,
        "url": canonical_url,
        "offers": {
            "@type": "Offer",
            "price": "0",
            "priceCurrency": "USD",
        },
    }
    detail_account = None
    strategy_accounts = (strategy_stats or {}).get('accounts') or []
    if selected_bot is not None and selected_bot.account_id:
        detail_account = selected_bot.account
    elif strategy_accounts:
        user = getattr(request, 'user', None)
        user_accounts = []
        if user is not None and getattr(user, 'is_authenticated', False):
            user_accounts = [acct for acct in strategy_accounts if acct.user_id == user.id]
        account_ids = [acct.id for acct in strategy_accounts]
        with_bots = set(
            BotConfig.objects.filter(account_id__in=account_ids)
            .values_list('account_id', flat=True)
            .distinct()
        )
        detail_account = (
            next((acct for acct in user_accounts if acct.id in with_bots), None)
            or next((acct for acct in strategy_accounts if acct.id in with_bots), None)
            or (user_accounts[0] if user_accounts else None)
            or strategy_accounts[0]
        )
    if detail_account is not None:
        portfolio_context = _account_detail_context(request, detail_account)
        if selected_bot is not None:
            portfolio_context['bots'] = [selected_bot] + [
                b for b in portfolio_context.get('bots', []) if b.id != selected_bot.id
            ]
            if not getattr(selected_bot, 'strategy_url', None):
                bot_strategy = strategy_for_type(selected_bot.strategy_type)
                selected_bot.strategy_url = (
                    reverse("trading:strategy_symbol", args=[bot_strategy.slug, selected_bot.symbol])
                    if bot_strategy is not None
                    else reverse("trading:account_detail", args=[detail_account.id])
                )
            portfolio_context['selected_bot'] = selected_bot
            portfolio_context['symbol'] = symbol
            portfolio_context['interval'] = interval
            portfolio_context['bot_kpi'] = _bot_kpi_stats(selected_bot)
            if path_symbol:
                bot_trades = Trade.objects.filter(bot_config=selected_bot).select_related(
                    'bot_config', 'bot_config__account'
                ).order_by('-entry_time')
                portfolio_context['symbol_detail'] = True
                portfolio_context['trade_symbol'] = selected_bot.symbol
                portfolio_context['trades'] = _annotate_trade_articles(list(bot_trades[:500]))
                portfolio_context['total_trades_count'] = bot_trades.count()
                if portfolio_context['trades']:
                    last_trade = portfolio_context['trades'][0]
                    end = last_trade.exit_time or timezone.now()
                    total_seconds = max(0, int((end - last_trade.entry_time).total_seconds()))
                    days, rem = divmod(total_seconds, 86400)
                    hours, rem = divmod(rem, 3600)
                    minutes = rem // 60
                    if days:
                        last_trade_duration = f"{days}d {hours}h"
                    elif hours:
                        last_trade_duration = f"{hours}h {minutes}m"
                    else:
                        last_trade_duration = f"{minutes}m"
                    portfolio_context['last_trade'] = last_trade
                    portfolio_context['last_trade_duration'] = last_trade_duration
                    last_trade_pnl = None
                    if last_trade.status == 'OPEN':
                        last_sig = (
                            SignalLog.objects.filter(bot_config=selected_bot)
                            .only('fast_ema', 'slow_ema', 'details', 'price')
                            .order_by('-timestamp')
                            .first()
                        )
                        levels = _open_trade_levels(selected_bot, last_trade, None, last_sig)
                        if levels.get('target') is not None:
                            portfolio_context['last_trade_target'] = float(levels['target'])
                        if last_sig is not None and last_sig.price is not None:
                            qty = float(last_trade.quantity or 0)
                            entry = float(last_trade.entry_price)
                            mark = float(last_sig.price)
                            last_trade_pnl = (
                                (entry - mark) * qty if last_trade.side == 'SHORT'
                                else (mark - entry) * qty
                            )
                    elif last_trade.pnl is not None:
                        last_trade_pnl = float(last_trade.pnl)
                    if last_trade_pnl is not None:
                        portfolio_context['last_trade_pnl'] = round(last_trade_pnl, 2)
        else:
            # The overview page still shows a replay for the first account bot;
            # surface that bot's KPIs above the chart instead of leaving them
            # duplicated inside the replay iframe.
            chart_bot = next(iter(portfolio_context.get('bots') or []), None)
            if chart_bot is not None:
                portfolio_context['bot_kpi'] = _bot_kpi_stats(chart_bot)
        portfolio_context.update({
            'strategy': strategy,
            'strategy_stats': strategy_stats,
            'strategy_view': True,
            'performance': performance,
            'recent_trades_page': recent_trades_page,
            'recent_trades_q': recent_trades_q,
            'recent_trades_total': recent_trades_total,
            'canonical_url': canonical_url,
            'meta_description': strategy.tagline,
            'strategy_json_ld': json.dumps(structured_data),
        })
        return render(request, 'trading/account_detail.html', portfolio_context)
    context = {
        'strategy': strategy,
        'strategy_stats': strategy_stats,
        'performance': performance,
        'recent_trades_page': recent_trades_page,
        'recent_trades_q': recent_trades_q,
        'recent_trades_total': recent_trades_total,
        'detail_account': detail_account,
        'strategy_slug': strategy.slug if strategy.has_lab else '',
        'initial_vwap_both': (
            _vwap_both_mode(request, strategy, selected_bot)
        ),
        'symbol': symbol,
        'interval': interval,
        'selected_bot': selected_bot,
        'params': params,
        'interval_choices': BotConfig.INTERVAL_CHOICES,
        'default_symbols': DEFAULT_BOT_SYMBOLS,
        'exit_gate_choices': EXIT_TREND_GATE_CHOICES,
        'canonical_url': canonical_url,
        'meta_description': strategy.tagline,
        'strategy_json_ld': json.dumps(structured_data),
    }
    return render(request, 'trading/strategy_detail.html', context)


def _vwap_both_mode(request, strategy, selected_bot) -> bool:
    """Legacy /strategy/vwap_both/ links ask for the long+short VWAP lab."""
    if strategy is None or strategy.slug != 'vwap':
        return False
    if (request.GET.get('mode') or '').strip().lower() == 'vwap_both':
        return True
    return bool(selected_bot and selected_bot.strategy_type == 'vwap_both')


def strategy_legacy_redirect_view(request, strategy_slug: str):
    """301 the old /strategy/<slug>/ URLs to /strategies/<slug>/."""
    from urllib.parse import parse_qsl, urlencode

    strategy = get_strategy(strategy_slug)
    target = (
        reverse('trading:strategy_detail', args=[strategy.slug])
        if strategy is not None
        else reverse('trading:strategies')
    )
    params = dict(parse_qsl(request.META.get('QUERY_STRING', ''), keep_blank_values=True))
    if str(strategy_slug).strip().lower() == 'vwap_both':
        params.setdefault('mode', 'vwap_both')
    if params:
        target = f"{target}?{urlencode(params)}"
    return HttpResponsePermanentRedirect(target)


def _accounts_dashboard_context(user=None):
    """Build the shared rich dashboard context for /accounts/ and /strategy-dashboard/.

    Includes portfolio breakdown per account, 6-month trade calendars, per-bot
    stats, open positions, today's trade log and live mark-price payloads.
    Accounts attached to a strategy read their ledger from AccountTrade; legacy
    accounts without an attachment fall back to source Trade rows.
    Normal (non-staff) users only see the accounts they own.
    """
    from django.db.models import Count, Q, Sum
    from django.db.models.functions import TruncDate

    # The live mirror account is not needed on this overview.
    accounts_qs = TradingAccount.objects.exclude(environment='LIVE').order_by('id')
    if user is not None and getattr(user, 'is_authenticated', False) and not (
        getattr(user, 'is_staff', False) or getattr(user, 'is_superuser', False)
    ):
        accounts_qs = accounts_qs.filter(user=user)
    accounts = list(accounts_qs)
    visible_ids = [acct.id for acct in accounts]

    attached_ids = set(
        AccountStrategy.objects.filter(account_id__in=visible_ids).values_list('account_id', flat=True)
    )
    ledger_ids = set(
        AccountTrade.objects.filter(account_id__in=visible_ids)
        .values_list('account_id', flat=True)
        .distinct()
    )
    use_ledger = {
        acct_id: (acct_id in attached_ids or acct_id in ledger_ids)
        for acct_id in visible_ids
    }

    account_rows = [
        {
            'account': acct,
            'bots_active': acct.bots.filter(is_active=True).count(),
            'bots_total': acct.bots.count(),
        }
        for acct in accounts
    ]

    # Closed-trade stats per bot (wins, losses, realized PnL) for the bots table.
    stats_by_bot = {
        row['bot_config_id']: row
        for row in (
            Trade.objects.filter(status='CLOSED', bot_config__account_id__in=visible_ids)
            .values('bot_config_id')
            .annotate(
                wins=Count('id', filter=Q(pnl__gt=0)),
                losses=Count('id', filter=Q(pnl__lte=0)),
                realized=Sum('pnl'),
                trades=Count('id'),
            )
        )
    }

    def _closed_summary(queryset, key_field):
        out = {}
        for row in (
            queryset.values(key_field)
            .annotate(
                wins=Count('id', filter=Q(pnl__gt=0)),
                losses=Count('id', filter=Q(pnl__lte=0)),
                realized=Sum('pnl'),
                trades=Count('id'),
            )
        ):
            out[row[key_field]] = row
        return out

    source_closed = _closed_summary(
        Trade.objects.filter(status='CLOSED', bot_config__account_id__in=visible_ids),
        'bot_config__account_id',
    )
    ledger_closed = _closed_summary(
        AccountTrade.objects.filter(status='CLOSED', account_id__in=visible_ids),
        'account_id',
    )

    source_open = list(
        Trade.objects.filter(status='OPEN', bot_config__account_id__in=visible_ids)
        .select_related('bot_config')
    )
    open_by_bot = {tr.bot_config_id: tr for tr in source_open}
    source_open_by_account = {}
    for tr in source_open:
        source_open_by_account.setdefault(tr.bot_config.account_id, []).append(tr)
    ledger_open_by_account = {}
    for tr in (
        AccountTrade.objects.filter(status='OPEN', account_id__in=visible_ids)
        .select_related('source_trade', 'source_trade__bot_config')
    ):
        ledger_open_by_account.setdefault(tr.account_id, []).append(tr)

    # Today's trades (IST day) per account for the Trade Log.
    day_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    source_day_by_account = {}
    for tr in (
        Trade.objects.filter(
            bot_config__account_id__in=visible_ids,
            entry_time__gte=day_start,
        )
        .select_related('bot_config')
        .order_by('-entry_time', '-id')
    ):
        source_day_by_account.setdefault(tr.bot_config.account_id, []).append(tr)
    ledger_day_by_account = {}
    for tr in (
        AccountTrade.objects.filter(account_id__in=visible_ids, entry_time__gte=day_start)
        .select_related('source_trade', 'source_trade__bot_config')
        .order_by('-entry_time', '-id')
    ):
        ledger_day_by_account.setdefault(tr.account_id, []).append(tr)

    # GitHub-style trade calendar (last 26 weeks, IST day) per account.
    today_local = timezone.localtime().date()
    cal_start, cal_end, cal_label = _calendar_window(today_local)

    def _calendar_map(queryset, key_field):
        out = {}
        for r in (
            queryset.filter(
                entry_time__date__gte=cal_start,
                entry_time__date__lte=cal_end,
            )
            .annotate(day=TruncDate('entry_time', tzinfo=timezone.get_current_timezone()))
            .values(key_field, 'day')
            .annotate(
                cnt=Count('id'),
                wins=Count('id', filter=Q(status='CLOSED', pnl__gt=0)),
                losses=Count('id', filter=Q(status='CLOSED', pnl__lte=0)),
                net=Sum('pnl'),
            )
        ):
            out.setdefault(r[key_field], {})[r['day']] = r
        return out

    source_cal = _calendar_map(
        Trade.objects.filter(bot_config__account_id__in=visible_ids),
        'bot_config__account_id',
    )
    ledger_cal = _calendar_map(
        AccountTrade.objects.filter(account_id__in=visible_ids),
        'account_id',
    )

    def _cal_cell_color(cnt: int, net: Decimal) -> str:
        if not cnt:
            return '#161c26'
        base = (244, 63, 94) if (net is not None and net < 0) else (16, 185, 129)
        if cnt <= 1:
            alpha = 0.35
        elif cnt <= 3:
            alpha = 0.55
        elif cnt <= 6:
            alpha = 0.78
        else:
            alpha = 1.0
        return f'rgba({base[0]},{base[1]},{base[2]},{alpha})'

    def _calendar_weeks_for(day_stats):
        weeks, week = [], []
        day = cal_start
        while day <= cal_end:
            st = day_stats.get(day)
            cnt = int(st['cnt']) if st else 0
            wins = int(st['wins'] or 0) if st else 0
            losses = int(st['losses'] or 0) if st else 0
            net = (st['net'] or Decimal('0')) if st else Decimal('0')
            title = f"{day.strftime('%a %d %b %Y')} · {cnt} trade{'s' if cnt != 1 else ''}"
            if cnt:
                title += f" · {wins}W/{losses}L · PnL {net:+.2f}"
            week.append({'date': day, 'count': cnt, 'color': _cal_cell_color(cnt, net), 'title': title})
            if len(week) == 7:
                weeks.append(week)
                week = []
            day += timedelta(days=1)
        if week:
            weeks.append(week)
        return weeks

    breakdown = []
    for acct in accounts:
        use_acct_ledger = use_ledger.get(acct.id, False)
        bots = list(acct.bots.order_by('id'))
        bot_rows = []
        total_cash = Decimal('0')
        for bot in bots:
            st = stats_by_bot.get(bot.id) or {}
            wins = int(st.get('wins') or 0)
            losses = int(st.get('losses') or 0)
            realized = Decimal(st.get('realized') or 0)
            total_cash += Decimal(bot.current_cash or 0)
            open_trade = open_by_bot.get(bot.id)
            try:
                from trading.services import volatility as _vol
                move_5d = _vol.daily_move_points(bot.symbol, days=15)
            except Exception:
                move_5d = None
            bot_rows.append({
                'bot': bot,
                'wins': wins,
                'losses': losses,
                'realized': realized,
                'trades': int(st.get('trades') or 0),
                'move_5d': move_5d,
                'open_trade': open_trade,
                'strategy_slug': strategy_slug_for_type(bot.strategy_type),
                'strategy_name': (strategy_for_type(bot.strategy_type).name
                                  if strategy_for_type(bot.strategy_type) else bot.get_strategy_type_display()),
            })

        chosen_closed = (
            ledger_closed.get(acct.id) if use_acct_ledger else source_closed.get(acct.id)
        ) or {}
        total_wins = int(chosen_closed.get('wins') or 0)
        total_losses = int(chosen_closed.get('losses') or 0)
        total_realized = Decimal(chosen_closed.get('realized') or 0)

        positions = (
            ledger_open_by_account.get(acct.id, [])
            if use_acct_ledger
            else source_open_by_account.get(acct.id, [])
        )
        total_open_cost = sum((Decimal(tr.cost or 0) for tr in positions), Decimal('0'))

        day_trades = (
            ledger_day_by_account.get(acct.id, [])
            if use_acct_ledger
            else source_day_by_account.get(acct.id, [])
        )
        day_closed = [t for t in day_trades if t.status == 'CLOSED' and t.pnl is not None]
        day_wins = sum(1 for t in day_closed if t.pnl > 0)
        day_losses = sum(1 for t in day_closed if t.pnl <= 0)
        day_pnl = sum((t.pnl for t in day_closed), Decimal('0'))
        day_open = sum(1 for t in day_trades if t.status != 'CLOSED')
        peer = next((x for x in accounts if x.id != acct.id), acct)
        try:
            _snap = PortfolioSnapshot.objects.filter(account=acct).order_by('-as_of', '-id').first()
        except Exception:
            _snap = None
        strategies = list(acct.account_strategies.select_related('strategy').order_by('id'))
        breakdown.append({
            'account': acct,
            'compare_peer_id': peer.id,
            'strategies': strategies,
            'uses_account_trades': use_acct_ledger,
            'bots': bot_rows,
            'wins': total_wins,
            'losses': total_losses,
            'realized': total_realized,
            'cash': total_cash,
            'open_cost': total_open_cost,
            'account_value': total_cash + total_open_cost,
            'positions': positions,
            'day_trades': day_trades,
            'day_count': len(day_trades),
            'day_wins': day_wins,
            'day_losses': day_losses,
            'day_pnl': day_pnl,
            'day_open': day_open,
            'snap_sharpe': float(_snap.sharpe) if _snap else None,
            'snap_sortino': float(_snap.sortino) if _snap else None,
            'snap_calmar': float(_snap.calmar) if _snap else None,
            'calendar_weeks': _calendar_weeks_for(
                (ledger_cal.get(acct.id, {}) if use_acct_ledger else source_cal.get(acct.id, {}))
            ),
            'calendar_label': cal_label,
        })

    context = {
        'accounts': accounts,
        'account_rows': account_rows,
        'breakdown': breakdown,
        'environment_choices': TradingAccount.ENVIRONMENT_CHOICES,
        'market_choices': TradingAccount.MARKET_CHOICES,
        'default_symbols': DEFAULT_BOT_SYMBOLS,
    }
    return context

def accounts_view(request):
    """Dedicated Super Admin page listing active TradingAccounts with a portfolio
    breakdown (account value, per-bot W/L + realized PnL, open positions)."""
    return render(request, 'trading/accounts.html', _accounts_dashboard_context(request.user))


def strategy_dashboard_view(request):
    """Strategy Dashboard: a faithful copy of the rich accounts dashboard,
    kept alongside /accounts/ so the strategy showcase is never lost."""
    return render(request, 'trading/strategy_dashboard.html', _accounts_dashboard_context(request.user))


def accounts_compare_view(request):
    """Side-by-side performance comparison between two trading accounts."""
    from django.db.models import Sum

    accounts = list(TradingAccount.objects.exclude(environment='LIVE').order_by('id'))

    def _qid(name, default):
        try:
            return int(request.GET.get(name))
        except (TypeError, ValueError):
            return default

    default_a = accounts[0].id if accounts else None
    default_b = (accounts[1].id if len(accounts) > 1 else default_a)
    ida = _qid('a', default_a)
    idb = _qid('b', default_b)
    acct_a = next((x for x in accounts if x.id == ida), accounts[0] if accounts else None)
    acct_b = next((x for x in accounts if x.id == idb), (accounts[1] if len(accounts) > 1 else acct_a))

    today_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)

    def stats(acct):
        if acct is None:
            return None
        trades = Trade.objects.filter(bot_config__account=acct)
        closed_qs = trades.filter(status='CLOSED', pnl__isnull=False)
        closed = list(closed_qs.values('symbol', 'pnl', 'exit_time', 'bot_config__strategy_type'))
        wins = sum(1 for t in closed if float(t['pnl'] or 0) > 0)
        losses = sum(1 for t in closed if float(t['pnl'] or 0) <= 0)
        net = sum(float(t['pnl'] or 0) for t in closed)
        gp = sum(float(t['pnl']) for t in closed if float(t['pnl'] or 0) > 0)
        gl = -sum(float(t['pnl']) for t in closed if float(t['pnl'] or 0) < 0)
        pf = (gp / gl) if gl > 0 else (float('inf') if gp > 0 else 0.0)
        equity = peak = mdd = 0.0
        for t in sorted(closed, key=lambda x: x['exit_time'] or timezone.now()):
            equity += float(t['pnl'] or 0)
            peak = max(peak, equity)
            mdd = max(mdd, peak - equity)
        bots = list(acct.bots.all())
        cash = sum(float(b.current_cash or 0) for b in bots)
        open_trades = list(trades.filter(status='OPEN'))
        open_cost = sum(float(t.cost or 0) for t in open_trades)
        today = trades.filter(entry_time__gte=today_start)
        today_closed = [t for t in today if t.status == 'CLOSED' and t.pnl is not None]
        sym = {}
        for t in closed:
            d = sym.setdefault(t['symbol'], {'symbol': t['symbol'], 'trades': 0, 'wins': 0, 'losses': 0, 'net': 0.0})
            p = float(t['pnl'] or 0)
            d['trades'] += 1
            d['net'] += p
            if p > 0:
                d['wins'] += 1
            else:
                d['losses'] += 1
        strat = {}
        for t in closed:
            key = (t['bot_config__strategy_type'] or 'ema').upper()
            d = strat.setdefault(key, {'strategy': key, 'trades': 0, 'wins': 0, 'losses': 0, 'net': 0.0})
            p = float(t['pnl'] or 0)
            d['trades'] += 1
            d['net'] += p
            if p > 0:
                d['wins'] += 1
            else:
                d['losses'] += 1
        return {
            'account': acct,
            'bots_total': len(bots),
            'bots_active': sum(1 for b in bots if b.is_active),
            'total_trades': len(closed) + len(open_trades),
            'closed_trades': len(closed),
            'open_positions': len(open_trades),
            'wins': wins,
            'losses': losses,
            'win_rate': (wins / len(closed) * 100.0) if closed else 0.0,
            'net_pnl': net,
            'gross_profit': gp,
            'gross_loss': gl,
            'profit_factor': pf,
            'avg_trade': (net / len(closed)) if closed else 0.0,
            'max_dd': mdd,
            'cash': cash,
            'open_cost': open_cost,
            'account_value': cash + open_cost,
            'today_trades': len(today_closed),
            'today_wins': sum(1 for t in today_closed if float(t.pnl) > 0),
            'today_losses': sum(1 for t in today_closed if float(t.pnl) <= 0),
            'today_pnl': sum(float(t.pnl) for t in today_closed),
            'by_symbol': sym,
            'by_strategy': strat,
        }

    a = stats(acct_a)
    b = stats(acct_b)

    def _money(v):
        return ('-' if v < 0 else '+') + '$' + f'{abs(v):,.2f}'

    def _num(v, d=0):
        return f'{v:,.{d}f}'

    def _pct(v):
        return f'{v:,.1f}%'

    def _pf(v):
        return '∞' if v == float('inf') else f'{v:,.2f}'

    metric_defs = [
        ('Bots (active/total)', lambda s: f"{s['bots_active']}/{s['bots_total']}", None, None),
        ('Total trades', lambda s: _num(s['total_trades']), lambda s: s['total_trades'], True),
        ('Closed trades', lambda s: _num(s['closed_trades']), lambda s: s['closed_trades'], True),
        ('Open positions', lambda s: _num(s['open_positions']), None, None),
        ('Wins', lambda s: _num(s['wins']), lambda s: s['wins'], True),
        ('Losses', lambda s: _num(s['losses']), lambda s: -s['losses'], True),
        ('Win rate', lambda s: _pct(s['win_rate']), lambda s: s['win_rate'], True),
        ('Net PnL', lambda s: _money(s['net_pnl']), lambda s: s['net_pnl'], True),
        ('Profit factor', lambda s: _pf(s['profit_factor']), lambda s: (s['profit_factor'] if s['profit_factor'] != float('inf') else 999), True),
        ('Avg / trade', lambda s: _money(s['avg_trade']), lambda s: s['avg_trade'], True),
        ('Max drawdown', lambda s: '$' + f"{s['max_dd']:,.2f}", lambda s: s['max_dd'], False),
        ('Account value', lambda s: '$' + f"{s['account_value']:,.2f}", lambda s: s['account_value'], True),
        ('Open cost', lambda s: '$' + f"{s['open_cost']:,.2f}", None, None),
        ("Today's trades", lambda s: _num(s['today_trades']), None, None),
        ("Today's PnL", lambda s: _money(s['today_pnl']), lambda s: s['today_pnl'], True),
    ]

    metrics = []
    if a and b:
        for label, disp, numeric, higher_better in metric_defs:
            av, bv = disp(a), disp(b)
            delta_txt, delta_cls = '—', 'text-gray-500'
            if numeric is not None:
                na, nb = numeric(a), numeric(b)
                d = na - nb
                if abs(d) < 1e-9:
                    delta_txt = '—'
                else:
                    good = (d >= 0) if higher_better else (d <= 0)
                    delta_cls = 'text-emerald-400' if good else 'text-rose-400'
                    if abs(na) >= 1000 or abs(nb) >= 1000:
                        delta_txt = ('+' if d >= 0 else '') + f'{d:,.2f}'
                    else:
                        delta_txt = ('+' if d >= 0 else '') + f'{d:,.2f}'
            metrics.append({'label': label, 'a': av, 'b': bv, 'delta': delta_txt, 'delta_cls': delta_cls})

    symbols = sorted(set((a or {}).get('by_symbol', {})) | set((b or {}).get('by_symbol', {})))
    symbol_rows = []
    for s in symbols:
        ra = (a or {}).get('by_symbol', {}).get(s)
        rb = (b or {}).get('by_symbol', {}).get(s)
        symbol_rows.append({'symbol': s, 'a': ra, 'b': rb})

    strategies = sorted(set((a or {}).get('by_strategy', {})) | set((b or {}).get('by_strategy', {})))
    strategy_rows = [{'strategy': s, 'a': (a or {}).get('by_strategy', {}).get(s), 'b': (b or {}).get('by_strategy', {}).get(s)} for s in strategies]

    return render(request, 'trading/account_compare.html', {
        'accounts': accounts,
        'acct_a': acct_a,
        'acct_b': acct_b,
        'a': a,
        'b': b,
        'metrics': metrics,
        'symbol_rows': symbol_rows,
        'strategy_rows': strategy_rows,
        'selected_a': acct_a.id if acct_a else '',
        'selected_b': acct_b.id if acct_b else '',
    })


def compare_symbol_accounts_view(request, symbol, account_a, account_b):
    """Compare one instrument across two accounts side by side."""
    symbol = (symbol or '').upper()
    acct_a = TradingAccount.objects.filter(id=account_a).first()
    acct_b = TradingAccount.objects.filter(id=account_b).first()
    today_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)

    def perf(acct):
        if acct is None:
            return None
        bot = BotConfig.objects.filter(account=acct, symbol__iexact=symbol).order_by('id').first()
        trades = Trade.objects.filter(bot_config__account=acct, symbol__iexact=symbol)
        closed = list(trades.filter(status='CLOSED', pnl__isnull=False).values('pnl', 'exit_time'))
        wins = sum(1 for t in closed if float(t['pnl'] or 0) > 0)
        losses = sum(1 for t in closed if float(t['pnl'] or 0) <= 0)
        net = sum(float(t['pnl'] or 0) for t in closed)
        gp = sum(float(t['pnl']) for t in closed if float(t['pnl'] or 0) > 0)
        gl = -sum(float(t['pnl']) for t in closed if float(t['pnl'] or 0) < 0)
        pf = (gp / gl) if gl > 0 else (float('inf') if gp > 0 else 0.0)
        equity = peak = mdd = 0.0
        for t in sorted(closed, key=lambda x: x['exit_time'] or timezone.now()):
            equity += float(t['pnl'] or 0)
            peak = max(peak, equity)
            mdd = max(mdd, peak - equity)
        open_trades = list(trades.filter(status='OPEN'))
        open_cost = sum(float(t.cost or 0) for t in open_trades)
        today_closed = [t for t in trades.filter(entry_time__gte=today_start)
                        if t.status == 'CLOSED' and t.pnl is not None]
        trade_rows = []
        for t in trades.order_by('-entry_time')[:60]:
            trade_rows.append({
                'entry_time': t.entry_time,
                'exit_time': t.exit_time,
                'side': t.side,
                'entry_price': float(t.entry_price),
                'exit_price': float(t.exit_price) if t.exit_price is not None else None,
                'quantity': float(t.quantity),
                'pnl': float(t.pnl) if t.pnl is not None else None,
                'status': t.status,
            })
        open_pos = None
        if bot is not None and open_trades:
            _ot = open_trades[0]
            _last_sig = (
                SignalLog.objects.filter(bot_config=bot)
                .only('fast_ema', 'slow_ema', 'details')
                .order_by('-timestamp')
                .first()
            )
            _lv = _open_trade_levels(bot, _ot, None, _last_sig)
            open_pos = {
                'trade_id': _ot.id,
                'side': _ot.side,
                'entry': float(_ot.entry_price),
                'stop_loss': _lv['stop_loss'],
                'trail': _lv['trail'],
                'target': _lv['target'],
            }
        return {
            'account': acct,
            'bot': bot,
            'trades': trade_rows,
            'open_position': open_pos,
            'strategy': (bot.strategy_type or '').upper() if bot else '—',
            'mode': bot.mode if bot else '—',
            'total_trades': len(closed) + len(open_trades),
            'closed_trades': len(closed),
            'open_positions': len(open_trades),
            'wins': wins,
            'losses': losses,
            'win_rate': (wins / len(closed) * 100.0) if closed else 0.0,
            'net_pnl': net,
            'profit_factor': pf,
            'avg_trade': (net / len(closed)) if closed else 0.0,
            'max_dd': mdd,
            'open_cost': open_cost,
            'today_trades': len(today_closed),
            'today_pnl': sum(float(t.pnl) for t in today_closed),
        }

    a = perf(acct_a)
    b = perf(acct_b)

    def _money(v):
        return ('-' if v < 0 else '+') + '$' + f'{abs(v):,.2f}'

    def _num(v, d=0):
        return f'{v:,.{d}f}'

    def _pf(v):
        return '∞' if v == float('inf') else f'{v:,.2f}'

    metric_defs = [
        ('Strategy', lambda s: s['strategy'], None, None),
        ('Mode', lambda s: s['mode'], None, None),
        ('Total trades', lambda s: _num(s['total_trades']), lambda s: s['total_trades'], True),
        ('Closed trades', lambda s: _num(s['closed_trades']), lambda s: s['closed_trades'], True),
        ('Open positions', lambda s: _num(s['open_positions']), None, None),
        ('Wins', lambda s: _num(s['wins']), lambda s: s['wins'], True),
        ('Losses', lambda s: _num(s['losses']), lambda s: -s['losses'], True),
        ('Win rate', lambda s: f"{s['win_rate']:,.1f}%", lambda s: s['win_rate'], True),
        ('Net PnL', lambda s: _money(s['net_pnl']), lambda s: s['net_pnl'], True),
        ('Profit factor', lambda s: _pf(s['profit_factor']), lambda s: (s['profit_factor'] if s['profit_factor'] != float('inf') else 999), True),
        ('Avg / trade', lambda s: _money(s['avg_trade']), lambda s: s['avg_trade'], True),
        ('Max drawdown', lambda s: '$' + f"{s['max_dd']:,.2f}", lambda s: s['max_dd'], False),
        ('Open cost', lambda s: '$' + f"{s['open_cost']:,.2f}", None, None),
        ("Today's trades", lambda s: _num(s['today_trades']), None, None),
        ("Today's PnL", lambda s: _money(s['today_pnl']), lambda s: s['today_pnl'], True),
    ]

    metrics = []
    if a and b:
        for label, disp, numeric, higher_better in metric_defs:
            delta_txt, delta_cls, winner = '—', 'text-gray-500', None
            if numeric is not None:
                na, nb = numeric(a), numeric(b)
                d = na - nb
                if abs(d) < 1e-9:
                    delta_txt = '—'
                else:
                    good = (d >= 0) if higher_better else (d <= 0)
                    delta_cls = 'text-emerald-400' if good else 'text-rose-400'
                    delta_txt = ('+' if d >= 0 else '') + f'{d:,.2f}'
                    winner = ('a' if d > 0 else 'b') if higher_better else ('a' if d < 0 else 'b')
            metrics.append({'label': label, 'a': disp(a), 'b': disp(b), 'delta': delta_txt, 'delta_cls': delta_cls, 'winner': winner})

    chart_a = (reverse('trading:bot_trades_chart', args=[a['bot'].id]) + '?at=end&live=1&track=0&nav=0') if (a and a['bot']) else None
    chart_b = (reverse('trading:bot_trades_chart', args=[b['bot'].id]) + '?at=end&live=1&track=0&nav=0') if (b and b['bot']) else None

    def _trade_json(stat):
        rows = []
        for t in (stat['trades'] if stat else []):
            et = t['entry_time']
            rows.append({
                'time': timezone.localtime(et).strftime('%d %b %H:%M') if et else '',
                'exit_time': timezone.localtime(t['exit_time']).strftime('%d %b %H:%M') if t.get('exit_time') else '',
                'side': t['side'],
                'entry': round(t['entry_price'], 2),
                'exit': round(t['exit_price'], 2) if t['exit_price'] is not None else None,
                'qty': round(t['quantity'], 4),
                'pnl': round(t['pnl'], 2) if t['pnl'] is not None else None,
            })
        return rows

    if request.GET.get('format') == 'json':
        return JsonResponse({
            'ok': True,
            'symbol': symbol,
            'metrics': metrics,
            'a': {'name': acct_a.name if acct_a else '', 'closed': (a or {}).get('closed_trades', 0),
                  'open': (a or {}).get('open_positions', 0), 'trades': _trade_json(a),
                  'open_position': (a or {}).get('open_position')},
            'b': {'name': acct_b.name if acct_b else '', 'closed': (b or {}).get('closed_trades', 0),
                  'open': (b or {}).get('open_positions', 0), 'trades': _trade_json(b),
                  'open_position': (b or {}).get('open_position')},
        })

    return render(request, 'trading/compare_symbol.html', {
        'symbol': symbol,
        'acct_a': acct_a,
        'acct_b': acct_b,
        'a': a,
        'b': b,
        'metrics': metrics,
        'chart_a_url': chart_a,
        'chart_b_url': chart_b,
    })


def _get_pm2_services_status():
    """Return PM2 status and last restart time (IST) for the 4 StockGame services."""
    import json
    import subprocess
    from datetime import datetime, timezone as dt_tz

    targets = ['stockgame', 'stockgame-bot', 'stockgame-ws-hub', 'stockgame-celery', 'stockgame-celery-beat']
    by_name = {}
    pm2_available = False
    try:
        out = subprocess.check_output(['pm2', 'jlist'], stderr=subprocess.DEVNULL, timeout=2).decode()
        procs = json.loads(out or '[]')
        pm2_available = True
        for p in procs:
            name = p.get('name')
            if name not in targets:
                continue
            env = p.get('pm2_env') or {}
            status = env.get('status') or 'unknown'
            uptime_ms = env.get('pm_uptime')
            restarted_str = '--'
            if uptime_ms:
                dt = datetime.fromtimestamp(uptime_ms / 1000.0, tz=dt_tz.utc)
                restarted_str = timezone.localtime(dt).strftime('%d %b %H:%M:%S IST')
            by_name[name] = {
                'name': name,
                'status': status,
                'restarted_at': restarted_str,
                'restarts': env.get('restart_time', 0),
            }
    except Exception:
        pass

    rows = []
    for name in targets:
        rows.append(by_name.get(name, {
            'name': name,
            'status': 'offline' if pm2_available else 'n/a',
            'restarted_at': '--',
            'restarts': 0,
        }))
    return rows


def _interval_timedelta(interval: str):
    """Convert a Binance kline interval string (e.g. '5m', '1h') to timedelta."""
    from datetime import timedelta
    mapping = {
        '1m': timedelta(minutes=1),
        '3m': timedelta(minutes=3),
        '5m': timedelta(minutes=5),
        '15m': timedelta(minutes=15),
        '30m': timedelta(minutes=30),
        '1h': timedelta(hours=1),
        '2h': timedelta(hours=2),
        '4h': timedelta(hours=4),
        '6h': timedelta(hours=6),
        '12h': timedelta(hours=12),
        '1d': timedelta(days=1),
    }
    return mapping.get((interval or '5m').lower(), timedelta(minutes=5))


def _account_detail_context(request, account):
    """Build the full portfolio-detail context (charts, bots, trades, signals)."""
    bots = list(BotConfig.objects.filter(account=account).select_related('account').order_by('id'))
    trade_qs = Trade.objects.filter(bot_config__account=account).select_related('bot_config', 'bot_config__account').order_by('-entry_time')
    signal_qs = SignalLog.objects.filter(bot_config__account=account).select_related('bot_config', 'bot_config__account').order_by('-timestamp')
    signals_list = list(signal_qs[:500])
    for s in signals_list:
        iv = s.bot_config.interval if s.bot_config else '5m'
        s.close_timestamp = s.timestamp + _interval_timedelta(iv)
    signals_list.sort(key=lambda s: (s.close_timestamp, s.id), reverse=True)
    active_count = sum(1 for b in bots if b.is_active)
    today = timezone.localtime().date()
    from django.db.models import Count, Q, Sum

    closed_by_bot = {
        row["bot_config_id"]: row
        for row in (
            Trade.objects.filter(
                bot_config__account=account, status="CLOSED", pnl__isnull=False
            )
            .values("bot_config_id")
            .annotate(
                net=Sum("pnl"),
                trades=Count("id"),
                wins=Count("id", filter=Q(pnl__gt=0)),
            )
        )
    }
    for bot in bots:
        row = closed_by_bot.get(bot.id) or {}
        bot.closed_pnl = row.get("net") or 0
        bot.closed_trades = row.get("trades") or 0
        bot.closed_wins = row.get("wins") or 0
        bot_strategy = strategy_for_type(bot.strategy_type)
        bot.strategy_url = (
            reverse("trading:strategy_symbol", args=[bot_strategy.slug, bot.symbol])
            if bot_strategy is not None
            else reverse("trading:account_detail", args=[account.id])
        )
    return {
        'account': account,
        'bots': bots,
        'trades': _annotate_trade_articles(
            list(trade_qs.filter(entry_time__date=today)[:500])
        ),
        'signals': signals_list,
        'signals_info': {str(s.id): s.message for s in signals_list},
        'total_trades_count': trade_qs.count(),
        'total_signals_count': signal_qs.count(),
        'active_bots_count': active_count,
        'total_bots_count': len(bots),
        'interval_choices': BotConfig.INTERVAL_CHOICES,
        'strategy_choices': BotConfig.STRATEGY_CHOICES,
        'mode_choices': BotConfig.MODE_CHOICES,
        'environment_choices': TradingAccount.ENVIRONMENT_CHOICES,
        'market_choices': TradingAccount.MARKET_CHOICES,
        'default_symbols': DEFAULT_BOT_SYMBOLS,
        'accounts_count': TradingAccount.objects.count(),
        'account_card': _build_account_cards([account])[0],
        'can_manage': bool(request.user.is_authenticated and (request.user.is_staff or request.user.is_superuser)),
        'today_ist': today.isoformat(),
        'sim_asset_version': _static_asset_version('trading/simulate3d.js'),
    }


def account_detail_view(request, account_id: int):
    """Public detail page showing a single TradingAccount, its bots, trades, and signals."""
    account = get_object_or_404(TradingAccount, id=account_id)
    return render(request, 'trading/account_detail.html', _account_detail_context(request, account))


def _bot_strategy_payload(bot):
    """Build labelled parameter rows and simulation config from a bot's saved settings."""
    strat = (bot.strategy_type or 'ema').lower()
    params = bot.strategy_params or {}
    param_rows = []
    param_fields = []
    sim_strategy = 'ema'
    sim_params = {}

    if strat == 'renko':
        sim_strategy = 'renko'
        sim_params = {
            'renko_timeframe': str(params.get('renko_timeframe', '3min')),
            'brick_multiplier': float(params.get('brick_multiplier', 2.0)),
            'entry_bricks': int(params.get('entry_bricks', 2)),
            'exit_bricks': int(params.get('exit_bricks', 2)),
            'htf_vwap_timeframe': str(params.get('htf_vwap_timeframe', '15min')),
            'htf_vwap_window': int(params.get('htf_vwap_window', 18)),
            'entry_vwap_window': int(params.get('entry_vwap_window', 18)),
            'tp_atr_mult': float(params.get('tp_atr_mult', 0.0)),
            'sl_atr_mult': float(params.get('sl_atr_mult', 0.0)),
            'breakeven_wait_min': int(params.get('breakeven_wait_min', 0)),
            'breakeven_min_bricks': float(params.get('breakeven_min_bricks', 0.25)),
            'stop_loss_bricks': float(params.get('stop_loss_bricks', 2.0)),
            'profit_arm_bricks': float(params.get('profit_arm_bricks', 2.0)),
            'profit_giveback_bricks': float(params.get('profit_giveback_bricks', 1.0)),
            'max_entry_dist_bricks': float(params.get('max_entry_dist_bricks', 0.0)),
        }
        param_rows = [
            {'label': 'Renko TF', 'value': sim_params['renko_timeframe']},
            {'label': 'Brick ×TR', 'value': f"{sim_params['brick_multiplier']:.2f}"},
            {'label': 'Entry Bricks', 'value': sim_params['entry_bricks']},
            {'label': 'Exit Bricks', 'value': sim_params['exit_bricks']},
            {'label': 'HTF VWAP', 'value': f"{sim_params['htf_vwap_timeframe']} ({sim_params['htf_vwap_window']})"},
            {'label': '5m VWAP', 'value': sim_params['entry_vwap_window']},
            {'label': 'TP ×ATR', 'value': f"{sim_params['tp_atr_mult']:.1f}"},
            {'label': 'SL ×ATR', 'value': f"{sim_params['sl_atr_mult']:.1f}"},
            {'label': 'BE Wait (m)', 'value': sim_params['breakeven_wait_min']},
            {'label': 'Hard SL (b)', 'value': f"{sim_params['stop_loss_bricks']:.1f}"},
            {'label': 'Profit Lock (b)', 'value': f"{sim_params['profit_arm_bricks']:.2f}/{sim_params['profit_giveback_bricks']:.2f}"},
            {'label': 'Max Entry Dist (b)', 'value': f"{sim_params['max_entry_dist_bricks']:.2f}"},
        ]
        param_fields = [
            {'key': 'brick_multiplier', 'label': 'Brick ×TR', 'type': 'number', 'value': sim_params['brick_multiplier'], 'step': 0.1, 'min': 0.2},
            {'key': 'entry_bricks', 'label': 'Entry Bricks', 'type': 'number', 'value': sim_params['entry_bricks'], 'step': 1, 'min': 1},
            {'key': 'exit_bricks', 'label': 'Exit Bricks', 'type': 'number', 'value': sim_params['exit_bricks'], 'step': 1, 'min': 1},
            {'key': 'htf_vwap_window', 'label': '1h VWAP Win', 'type': 'number', 'value': sim_params['htf_vwap_window'], 'step': 1, 'min': 1},
            {'key': 'entry_vwap_window', 'label': '5m VWAP Win', 'type': 'number', 'value': sim_params['entry_vwap_window'], 'step': 1, 'min': 1},
            {'key': 'tp_atr_mult', 'label': 'TP ×ATR', 'type': 'number', 'value': sim_params['tp_atr_mult'], 'step': 0.25, 'min': 0},
            {'key': 'sl_atr_mult', 'label': 'SL ×ATR', 'type': 'number', 'value': sim_params['sl_atr_mult'], 'step': 0.25, 'min': 0},
            {'key': 'breakeven_wait_min', 'label': 'BE Wait (m)', 'type': 'number', 'value': sim_params['breakeven_wait_min'], 'step': 5, 'min': 0},
            {'key': 'breakeven_min_bricks', 'label': 'BE Min Brick', 'type': 'number', 'value': sim_params['breakeven_min_bricks'], 'step': 0.05, 'min': 0},
            {'key': 'stop_loss_bricks', 'label': 'Hard SL (b)', 'type': 'number', 'value': sim_params['stop_loss_bricks'], 'step': 0.5, 'min': 0},
            {'key': 'profit_arm_bricks', 'label': 'Profit Arm (b)', 'type': 'number', 'value': sim_params['profit_arm_bricks'], 'step': 0.25, 'min': 0},
            {'key': 'profit_giveback_bricks', 'label': 'Profit Giveback (b)', 'type': 'number', 'value': sim_params['profit_giveback_bricks'], 'step': 0.25, 'min': 0},
            {'key': 'max_entry_dist_bricks', 'label': 'Max Entry Dist (b)', 'type': 'number', 'value': sim_params['max_entry_dist_bricks'], 'step': 0.5, 'min': 0},
        ]
    elif strat == 'stddev':
        sim_strategy = 'stddev'
        sim_params = {
            'deviation_factor': float(params.get('deviation_factor', 1.4)),
            'chunk_size': int(params.get('chunk_size', 500)),
            'rolling': bool(params.get('rolling', True)),
            'min_degree': float(params.get('min_degree', 45.0)),
            'use_slope': bool(params.get('use_slope', True)),
            'slope_lookback': int(params.get('slope_lookback', 50)),
            'profit_lock_sigma': float(params.get('profit_lock_sigma', 1.25)),
            'profit_lock_gap_sigma': float(params.get('profit_lock_gap_sigma', 0.75)),
            'stop_loss_sigma': float(params.get('stop_loss_sigma', 1.0)),
            'trail_sigma': float(params.get('trail_sigma', 1.0)),
            'slope_decay_deg': float(params.get('slope_decay_deg', 20.0)),
            'slope_exit_mid_confirm': bool(params.get('slope_exit_mid_confirm', True)),
            'profit_arm_sigma': float(params.get('profit_arm_sigma', 1.2)),
            'profit_giveback_sigma': float(params.get('profit_giveback_sigma', 0.25)),
            'entry_vwap_window': int(params.get('entry_vwap_window', 21)),
            'exit_vwap_window': int(params.get('exit_vwap_window', 9)),
            'entry_confirm_bars': int(params.get('entry_confirm_bars', 1)),
            'exit_confirm_bars': int(params.get('exit_confirm_bars', 1)),
            'exit_body_multiplier': float(params.get('exit_body_multiplier', 0.75)),
            'exit_trend_gate': int(params.get('exit_trend_gate', 1)),
        }
        param_rows = [
            {'label': 'Mode', 'value': 'Rolling' if sim_params['rolling'] else 'Static'},
            {'label': 'Chunk', 'value': sim_params['chunk_size']},
            {'label': 'Dev σ', 'value': f"{sim_params['deviation_factor']:.2f}"},
            {'label': 'Entry', 'value': 'VWAP Cross'},
            {'label': 'Min Deg', 'value': f"{sim_params['min_degree']:.0f}°"},
            {'label': 'Entry VWAP', 'value': sim_params['entry_vwap_window']},
            {'label': 'Exit VWAP', 'value': sim_params['exit_vwap_window']},
            {'label': 'Confirm', 'value': f"{sim_params['entry_confirm_bars']}/{sim_params['exit_confirm_bars']}"},
            {'label': 'Stop σ', 'value': f"{sim_params['stop_loss_sigma']:.2f}"},
            {'label': 'Arm σ', 'value': f"{sim_params['profit_arm_sigma']:.2f}"},
            {'label': 'Give-back σ', 'value': f"{sim_params['profit_giveback_sigma']:.2f}"},
            {'label': 'Slope Filter', 'value': 'On' if sim_params['use_slope'] else 'Off'},
            {'label': 'Slope Bars', 'value': sim_params['slope_lookback']},
            {'label': 'Exit Gate', 'value': sim_params['exit_trend_gate']},
        ]
        param_fields = [
            {'key': 'deviation_factor', 'label': 'Dev σ', 'type': 'number', 'value': sim_params['deviation_factor'], 'step': 0.05, 'min': 0},
            {'key': 'chunk_size', 'label': 'Chunk', 'type': 'number', 'value': sim_params['chunk_size'], 'step': 50, 'min': 1},
            {'key': 'rolling', 'label': 'Rolling', 'type': 'bool', 'value': sim_params['rolling']},
            {'key': 'min_degree', 'label': 'Min Deg', 'type': 'number', 'value': sim_params['min_degree'], 'step': 1},
            {'key': 'use_slope', 'label': 'Slope Filter', 'type': 'bool', 'value': sim_params['use_slope']},
            {'key': 'slope_lookback', 'label': 'Slope Bars', 'type': 'number', 'value': sim_params['slope_lookback'], 'step': 5, 'min': 1},
            {'key': 'entry_vwap_window', 'label': 'Entry VWAP', 'type': 'number', 'value': sim_params['entry_vwap_window'], 'step': 1, 'min': 1},
            {'key': 'exit_vwap_window', 'label': 'Exit VWAP', 'type': 'number', 'value': sim_params['exit_vwap_window'], 'step': 1, 'min': 1},
            {'key': 'entry_confirm_bars', 'label': 'Entry Confirm', 'type': 'number', 'value': sim_params['entry_confirm_bars'], 'step': 1, 'min': 0},
            {'key': 'exit_confirm_bars', 'label': 'Exit Confirm', 'type': 'number', 'value': sim_params['exit_confirm_bars'], 'step': 1, 'min': 0},
            {'key': 'exit_body_multiplier', 'label': 'Exit Body ×', 'type': 'number', 'value': sim_params['exit_body_multiplier'], 'step': 0.05, 'min': 0.1},
            {'key': 'stop_loss_sigma', 'label': 'Stop σ', 'type': 'number', 'value': sim_params['stop_loss_sigma'], 'step': 0.05, 'min': 0},
            {'key': 'profit_arm_sigma', 'label': 'Arm σ', 'type': 'number', 'value': sim_params['profit_arm_sigma'], 'step': 0.25, 'min': 0},
            {'key': 'profit_giveback_sigma', 'label': 'Give-back σ', 'type': 'number', 'value': sim_params['profit_giveback_sigma'], 'step': 0.25, 'min': 0},
            {'key': 'slope_decay_deg', 'label': 'Slope Decay', 'type': 'number', 'value': sim_params['slope_decay_deg'], 'step': 1, 'min': 0},
            {'key': 'exit_trend_gate', 'label': 'Exit Gate', 'type': 'number', 'value': sim_params['exit_trend_gate'], 'step': 1, 'min': 0},
        ]
    elif strat in ('vwap', 'vwap_both'):
        sim_strategy = 'vwap_both' if strat == 'vwap_both' else 'vwap'
        sim_params = {
            'vwap_window': int(params.get('vwap_window', 21)),
            'deviation_factor': float(params.get('deviation_factor', 0.3)),
            'tp_pct': float(params.get('tp_pct', 1.0)),
            'sl_pct': float(params.get('sl_pct', 0.3)),
        }
        param_rows = [
            {'label': 'VWAP Window', 'value': sim_params['vwap_window']},
            {'label': 'Dev σ', 'value': f"{sim_params['deviation_factor']:.2f}"},
            {'label': 'Take Profit', 'value': f"{sim_params['tp_pct']:.2f}%"},
            {'label': 'Stop Loss', 'value': f"{sim_params['sl_pct']:.2f}%"},
        ]
        param_fields = [
            {'key': 'vwap_window', 'label': 'VWAP Window', 'type': 'number', 'value': sim_params['vwap_window'], 'step': 1, 'min': 2},
            {'key': 'deviation_factor', 'label': 'Dev σ', 'type': 'number', 'value': sim_params['deviation_factor'], 'step': 0.05, 'min': 0},
            {'key': 'tp_pct', 'label': 'Take Profit %', 'type': 'number', 'value': sim_params['tp_pct'], 'step': 0.1, 'min': 0},
            {'key': 'sl_pct', 'label': 'Stop Loss %', 'type': 'number', 'value': sim_params['sl_pct'], 'step': 0.1, 'min': 0},
        ]
    else:
        sim_strategy = 'ema'
        sim_params = {
            'fast_ema_period': int(bot.fast_ema_period),
            'slow_ema_period': int(bot.slow_ema_period),
            'vslow_ema_period': int(bot.vslow_ema_period),
        }
        param_rows = [
            {'label': 'Fast EMA', 'value': sim_params['fast_ema_period']},
            {'label': 'Slow EMA', 'value': sim_params['slow_ema_period']},
            {'label': 'VSlow Trend', 'value': sim_params['vslow_ema_period']},
        ]
        param_fields = [
            {'key': 'fast_ema_period', 'label': 'Fast EMA', 'type': 'number', 'value': sim_params['fast_ema_period'], 'step': 1, 'min': 1},
            {'key': 'slow_ema_period', 'label': 'Slow EMA', 'type': 'number', 'value': sim_params['slow_ema_period'], 'step': 1, 'min': 1},
            {'key': 'vslow_ema_period', 'label': 'VSlow Trend', 'type': 'number', 'value': sim_params['vslow_ema_period'], 'step': 1, 'min': 1},
        ]

    default_qty = float(bot.order_qty) if bot.order_qty else ''
    if (bot.symbol or '').upper() == 'BTCUSDT':
        default_qty = 1.0
    param_fields.append({
        'key': 'qty',
        'label': 'Qty',
        'type': 'number',
        'value': default_qty,
        'step': 0.001,
        'min': 0,
        'placeholder': 'auto',
    })
    param_fields.append({
        'key': 'interval',
        'label': 'Time',
        'type': 'select',
        'value': bot.interval,
        'options': [{'value': v, 'label': lbl} for v, lbl in BotConfig.INTERVAL_CHOICES],
    })

    sim_config = {
        'symbol': bot.symbol,
        'interval': bot.interval,
        'strategy': sim_strategy,
        'qty': float(bot.order_qty) if bot.order_qty else 1.0,
        'fee_pct': float(bot.fee_pct) * 100.0,
        'params': sim_params,
    }
    return param_rows, param_fields, sim_params, sim_config


def _trades_replay_payload(bot, overrides=None, remove_params=None):
    """Build a simulator-compatible replay payload from the bot's actual executed trades."""
    import bisect
    import math

    params = dict(bot.strategy_params or {})
    for key in (remove_params or []):
        params.pop(key, None)
    valid_intervals = {k for k, _ in BotConfig.INTERVAL_CHOICES}
    req_iv = str((overrides or {}).get("interval") or "").strip()
    chart_interval = req_iv if req_iv in valid_intervals else bot.interval
    for key, value in (overrides or {}).items():
        if key not in ("interval", "qty"):
            params[key] = value
    strat = (bot.strategy_type or 'ema').lower()

    # Renko brick size is adaptive to the sample length. The live bot requests
    # 1500 candles, so use the same window here or the replay/backtest grid
    # (brick colours, SL/TP distances) will not match what the bot actually saw.
    fetch_limit = 1500 if strat == 'renko' else 10000

    try:
        market = (bot.account.market if bot.account_id else "futures") or "futures"
        raw_df = _public_client(market).fetch_klines_history(
            symbol=bot.symbol, interval=chart_interval, limit=fetch_limit
        )
    except Exception:
        raw_df = BinanceService.for_bot(bot).fetch_klines_history(
            symbol=bot.symbol, interval=chart_interval, limit=fetch_limit
        )
    if raw_df is None or len(raw_df) < 20:
        raise ValueError("Not enough candles to build the executed-trades replay.")
    df = to_heikin_ashi(raw_df)

    # Prepare the same indicator columns the strategy uses for its live chart.
    if strat == 'renko':
        from trading.services.renko_strategy_service import RenkoStrategyService
        df_ind = RenkoStrategyService.prepare_dataframe(
            df,
            renko_timeframe=str(params.get('renko_timeframe', '3min')),
            brick_multiplier=float(params.get('brick_multiplier', 2.0)),
            entry_bricks=int(params.get('entry_bricks', 2)),
            exit_bricks=int(params.get('exit_bricks', 2)),
            htf_vwap_timeframe=str(params.get('htf_vwap_timeframe', '15min')),
            htf_vwap_window=int(params.get('htf_vwap_window', 18)),
            entry_vwap_window=int(params.get('entry_vwap_window', 18)),
        )
    elif strat == 'stddev':
        from trading.services.std_dev_strategy_service import StdDevStrategyService
        df_ind = StdDevStrategyService.prepare_dataframe(
            df,
            deviation_factor=float(params.get('deviation_factor', 1.4)),
            chunk_size=int(params.get('chunk_size', 500)),
            rolling=bool(params.get('rolling', True)),
            min_degree=float(params.get('min_degree', 45.0)),
            use_slope=bool(params.get('use_slope', True)),
            slope_lookback=int(params.get('slope_lookback', 50)),
            entry_vwap_window=int(params.get('entry_vwap_window', 21)),
            exit_vwap_window=int(params.get('exit_vwap_window', 9)),
            entry_confirm_bars=int(params.get('entry_confirm_bars', 1)),
            exit_confirm_bars=int(params.get('exit_confirm_bars', 1)),
            exit_body_multiplier=float(params.get('exit_body_multiplier', 0.75)),
            htf_vwap_timeframe=str(params.get('htf_vwap_timeframe', '1h')),
            vwap_state_entry=bool(params.get('vwap_state_entry', False)),
            use_adx=bool(params.get('use_adx', False)),
            adx_threshold=float(params.get('adx_threshold', 20.0)),
            adx_period=int(params.get('adx_period', 14)),
            entry_buffer_sigma=float(params.get('entry_buffer_sigma', 0.0)),
            band_cross_sigma=float(params.get('band_cross_sigma', 0.0)),
        )
    elif strat in ('vwap', 'vwap_both'):
        from trading.services.vwap_strategy_service import VwapStrategyService
        df_ind = VwapStrategyService.prepare_dataframe(
            df,
            vwap_window=int(params.get('vwap_window', 21)),
            deviation_factor=float(params.get('deviation_factor', 0.3)),
        )
    else:
        from trading.services.strategy_service import StrategyService
        df_ind = StrategyService.calculate_emas(
            df,
            fast_period=bot.fast_ema_period,
            slow_period=bot.slow_ema_period,
            vslow_period=bot.vslow_ema_period,
        )

    def _arr(col):
        if col not in df_ind.columns:
            return None
        out = []
        for v in df_ind[col]:
            try:
                fv = float(v)
            except (TypeError, ValueError):
                out.append(None)
                continue
            out.append(fv if math.isfinite(fv) else None)
        return out

    times = [ts.isoformat() for ts in df_ind.index]
    times_ms = [int(ts.timestamp()) for ts in df_ind.index]
    spacing = (times_ms[1] - times_ms[0]) if len(times_ms) > 1 else 300

    def _snap(dt):
        if dt is None:
            return None, None
        u = int(dt.timestamp())
        i = bisect.bisect_left(times_ms, u)
        best = None
        for j in (i - 1, i):
            if 0 <= j < len(times_ms) and (best is None or abs(times_ms[j] - u) < abs(times_ms[best] - u)):
                best = j
        if best is None or abs(times_ms[best] - u) > spacing * 1.5:
            return None, None
        return best, times[best]

    last_close = float(df_ind['close'].iloc[-1]) if len(df_ind) else 0.0
    if bot.order_qty:
        qty = float(bot.order_qty)
    elif (bot.symbol or '').upper() == 'BTCUSDT':
        qty = 1.0
    else:
        qty = (float(bot.order_amount_usdt) / last_close) if last_close else 1.0

    trades = list(Trade.objects.filter(bot_config=bot).order_by('entry_time'))
    recent_trades = []
    markers = []
    signals = []
    closed = []
    open_count = 0
    for t in trades:
        entry_idx, entry_iso = _snap(t.entry_time)
        exit_idx, exit_iso = _snap(t.exit_time)
        entry_time = entry_iso or (t.entry_time.isoformat() if t.entry_time else None)
        exit_time = exit_iso or (t.exit_time.isoformat() if t.exit_time else None)
        pnl = float(t.pnl) if t.pnl is not None else None
        is_closed = t.exit_time is not None and pnl is not None
        side = 'SHORT' if t.side == 'SHORT' else 'LONG'
        trade_row = {
            'id': t.id,
            'account_name': bot.account.name if bot.account_id else 'Default',
            'symbol': bot.symbol,
            'status': 'CLOSED' if t.exit_time is not None else 'OPEN',
            'side': side,
            'entry_price': float(t.entry_price),
            'exit_price': float(t.exit_price) if t.exit_price is not None else None,
            'quantity': float(t.quantity) or 1.0,
            'pnl': pnl,
            'pnl_pct': float(t.pnl_pct) if t.pnl_pct is not None else None,
            'is_win': bool(t.is_win) if t.is_win is not None else (pnl is not None and pnl > 0),
            'entry_time': entry_time,
            'exit_time': exit_time,
            'notes': t.notes or '',
        }
        recent_trades.append(trade_row)
        if is_closed:
            closed.append(trade_row)
        elif t.exit_time is None:
            open_count += 1
        if entry_iso:
            markers.append({
                'id': t.id, 'side': side, 'quantity': float(t.quantity) or 1.0,
                'entry_time': entry_iso, 'entry_price': float(t.entry_price),
                'exit_time': exit_iso, 'exit_price': float(t.exit_price) if t.exit_price is not None else None,
            })
            signals.append({
                'timestamp': entry_iso, 'signal': 'BUY' if side == 'LONG' else 'SELL',
                'price': float(t.entry_price), 'executed': True, 'message': t.notes or '',
            })
        if exit_iso and t.exit_price is not None:
            signals.append({
                'timestamp': exit_iso, 'signal': 'BUYCLOSE' if side == 'LONG' else 'SELLCLOSE',
                'price': float(t.exit_price), 'executed': True, 'message': t.notes or '',
            })

    wins = sum(1 for t in closed if (t['pnl'] or 0) > 0)
    losses = len(closed) - wins
    net_pnl = sum(float(t['pnl'] or 0) for t in closed)
    equity = peak_equity = max_dd = 0.0
    for t in sorted(closed, key=lambda x: x.get('exit_time') or ''):
        equity += float(t['pnl'] or 0)
        peak_equity = max(peak_equity, equity)
        max_dd = max(max_dd, peak_equity - equity)
    summary = {
        'total_trades': len(closed),
        'open_trades': open_count,
        'wins': wins,
        'losses': losses,
        'win_rate': round(wins / len(closed) * 100, 1) if closed else 0.0,
        'net_pnl': round(net_pnl, 2),
        'max_drawdown': round(max_dd, 2),
        'signals_generated': len(signals),
        'candles_tested': len(df_ind) - 1,
    }

    chart = {
        'symbol': bot.symbol,
        'interval': chart_interval,
        'strategy': strat,
        'timestamps': times,
        'open': _arr('open'),
        'high': _arr('high'),
        'low': _arr('low'),
        'close': _arr('close'),
        'raw_open': [round(float(v), 6) for v in raw_df['open']] if len(raw_df) == len(df_ind) else _arr('open'),
        'raw_high': [round(float(v), 6) for v in raw_df['high']] if len(raw_df) == len(df_ind) else _arr('high'),
        'raw_low': [round(float(v), 6) for v in raw_df['low']] if len(raw_df) == len(df_ind) else _arr('low'),
        'raw_close': [round(float(v), 6) for v in raw_df['close']] if len(raw_df) == len(df_ind) else _arr('close'),
        'trade_markers': markers,
    }
    if strat in ('stddev', 'renko'):
        chart.update({
            'fast_ema': _arr('middle'),
            'slow_ema': _arr('upper'),
            'vslow_ema': _arr('lower'),
            'degree_series': _arr('degree'),
            'slope_series': [str(v) for v in df_ind['slope']],
            'stddev_bands': {
                'middle': _arr('middle'), 'upper': _arr('upper'), 'lower': _arr('lower'),
                'uppertwo': _arr('uppertwo'), 'lowertwo': _arr('lowertwo'),
                'upperthree': _arr('upperthree'), 'lowerthree': _arr('lowerthree'),
                'vwap': _arr('vwap'), 'exit_vwap': _arr('exit_vwap'),
                'vwap_1h': _arr('vwap_1h') if 'vwap_1h' in df_ind.columns else _arr('vwap'),
                'slope': str(df_ind['slope'].iloc[-1]),
                'degree': round(float(df_ind['degree'].iloc[-1]), 1),
            },
            'renko_brick_size': float(df_ind.attrs.get('renko_brick_size') or 0.0),
            'renko_init': {
                'low': float(df_ind['renko_low'].iloc[0]),
                'high': float(df_ind['renko_high'].iloc[0]),
                'dir': int(df_ind['renko_dir'].iloc[0]),
            } if len(df_ind) > 0 and 'renko_low' in df_ind.columns else None,
        })
        chart['pivots'] = []
    elif strat in ('vwap', 'vwap_both'):
        chart.update({
            'fast_ema': _arr('middle'), 'slow_ema': _arr('upper'), 'vslow_ema': _arr('lower'),
            'fast_std': {'u05': _arr('upper'), 'l05': _arr('lower'), 'u10': _arr('uppertwo'), 'l10': _arr('lowertwo')},
        })
    else:
        fast_col = f"EMA_{bot.fast_ema_period}"
        slow_col = f"EMA_{bot.slow_ema_period}"
        chart.update({
            'fast_ema': _arr(fast_col), 'slow_ema': _arr(slow_col), 'vslow_ema': _arr('EMA_VSLOW'),
            'fast_std': {
                'u05': _arr('EMA_STD_05_UP'), 'l05': _arr('EMA_STD_05_DN'),
                'u10': _arr('EMA_STD_10_UP'), 'l10': _arr('EMA_STD_10_DN'),
            },
        })

    return {
        'ok': True,
        'chart': chart,
        'summary': summary,
        'recent_trades': list(reversed(recent_trades)),
        'recent_signals': list(reversed(signals)),
        'sim_meta': {
            'source': 'trades',
            'symbol': bot.symbol,
            'interval': bot.interval,
            'strategy': strat,
            'qty': qty,
            'fee_pct': float(bot.fee_pct) * 100.0,
            'candles': len(df_ind),
            'last_price': last_close,
        },
    }


def bot_trades_chart_view(request, bot_id: int):
    """Executed-trades replay page, styled like the strategy simulator."""
    bot = get_object_or_404(BotConfig.objects.select_related('account'), id=bot_id)
    param_rows, param_fields, sim_params, sim_config = _bot_strategy_payload(bot)
    payload = {
        'bot': {
            'id': bot.id,
            'name': bot.name,
            'symbol': bot.symbol,
            'interval': bot.interval,
            'strategy_type': bot.strategy_type,
            'account_name': bot.account.name if bot.account_id else 'Default',
            'mode': bot.mode,
            'feed': 'Demo' if bot.account and bot.account.environment == 'DEMO' else (
                'Testnet' if bot.account and bot.account.environment == 'TESTNET' else (
                    'Paper' if bot.account and bot.account.environment == 'PAPER' else 'Live'
                )
            ),
            'account_id': bot.account_id,
            'initial_capital': float(bot.initial_capital),
        },
        'param_rows': param_rows,
        'param_fields': param_fields,
        'strategy_params': sim_params,
        'sim_config': sim_config,
        'source': 'trades',
    }
    back_url = reverse('trading:account_detail', args=[bot.account_id]) if bot.account_id else reverse('trading:dashboard')
    return render(request, 'trading/bot_simulate.html', {
        'bot': bot,
        'payload': payload,
        'chart_url': back_url,
        'back_url': back_url,
        'back_label': 'Back to Portfolio',
        'sim_source': 'trades',
        'hide_kpi': request.GET.get('embed') == '1',
        'hide_nav': request.GET.get('nav') == '0' or request.GET.get('embed') == '1',
        'page_title': 'Executed Trades Replay',
        'strategy': strategy_for_type(bot.strategy_type),
        'sim_asset_version': _static_asset_version('trading/simulate3d.js'),
    })


@require_POST
def api_bot_trades_replay_view(request, bot_id: int):
    """Return a simulator-compatible chart built from the bot's actual executed trades."""
    bot = get_object_or_404(BotConfig.objects.select_related('account'), id=bot_id)
    try:
        body = json.loads(request.body.decode('utf-8')) if request.body else {}
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Invalid JSON payload.'}, status=400)
    if not isinstance(body, dict):
        body = {}
    overrides = body.get('params') if isinstance(body.get('params'), dict) else {}
    remove_params = body.get('remove_params')
    if not isinstance(remove_params, list):
        remove_params = []
    remove_params = [str(k) for k in remove_params if isinstance(k, str)]
    try:
        data = _trades_replay_payload(bot, overrides, remove_params)
    except Exception as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
    return JsonResponse(data)


def bot_compare_view(request, bot_id: int):
    """Side-by-side executed-trades replay and strategy backtest for one bot."""
    bot = get_object_or_404(BotConfig.objects.select_related('account'), id=bot_id)
    market = (bot.account.market if bot.account_id else 'futures') or 'futures'
    query = f'?at=end&live=1&market={market}&track=0&nav=0'
    return render(request, 'trading/bot_compare.html', {
        'bot': bot,
        'trades_url': reverse('trading:bot_trades_chart', args=[bot.id]) + query,
        'backtest_url': reverse('trading:bot_simulate', args=[bot.id]) + query,
        'strategy': strategy_for_type(bot.strategy_type),
    })


def bot_simulate_view(request, bot_id: int):
    """Dedicated full-page replay/simulation for one bot's strategy."""
    bot = get_object_or_404(BotConfig.objects.select_related('account'), id=bot_id)
    param_rows, param_fields, sim_params, sim_config = _bot_strategy_payload(bot)
    payload = {
        'bot': {
            'id': bot.id,
            'name': bot.name,
            'symbol': bot.symbol,
            'interval': bot.interval,
            'strategy_type': bot.strategy_type,
            'account_name': bot.account.name if bot.account_id else 'Default',
            'mode': bot.mode,
            'feed': 'Demo' if bot.account and bot.account.environment == 'DEMO' else (
                'Testnet' if bot.account and bot.account.environment == 'TESTNET' else (
                    'Paper' if bot.account and bot.account.environment == 'PAPER' else 'Live'
                )
            ),
            'account_id': bot.account_id,
            'initial_capital': float(bot.initial_capital),
        },
        'param_rows': param_rows,
        'param_fields': param_fields,
        'strategy_params': sim_params,
        'sim_config': sim_config,
    }
    return render(request, 'trading/bot_simulate.html', {
        'bot': bot,
        'payload': payload,
        'chart_url': reverse('trading:bot_trades_chart', args=[bot.id]),
        'strategy': strategy_for_type(bot.strategy_type),
        'hide_nav': request.GET.get('nav') == '0' or request.GET.get('embed') == '1',
        'sim_asset_version': _static_asset_version('trading/simulate3d.js'),
    })


def binance_setup_view(request):
    """Step-by-step guide for creating a Binance Demo account, API keys, and activating Futures."""
    canonical_url = request.build_absolute_uri(reverse('trading:binance_setup'))
    import json as _json
    return render(request, 'trading/binance_setup.html', {
        'canonical_url': canonical_url,
        'meta_description': 'Step-by-step guide to create a Binance Demo account, enable Futures and connect API keys to QuantBots.co.',
        'page_title': 'Binance Demo & Futures Setup Guide | QuantBots.co',
        'json_ld': _json.dumps({
            "@context": "https://schema.org",
            "@type": "HowTo",
            "name": "How to set up a Binance Demo account and connect API keys",
            "description": "Create a Binance Demo account, enable Futures trading and connect API credentials to QuantBots.co.",
            "url": canonical_url,
        }),
    })


def _open_trade_levels(bot, trade, live_price, last_sig):
    """Derive an open trade's Stop-Loss, Trailing-SL and Target in price points.

    Uses the stored volatility stop for SL and the bot's current indicator
    scale (Renko brick size or StdDev band deviation) for the target/trail so
    the UI can show live risk/reward without recomputing the full strategy.
    """
    params = dict(bot.strategy_params or {})
    entry = float(trade.entry_price)
    is_short = trade.side == 'SHORT'
    px = float(live_price) if live_price is not None else entry
    strat = (bot.strategy_type or 'ema').lower()
    stop_loss = float(trade.stop_price) if trade.stop_price is not None else None
    stored_target = float(trade.target_price) if getattr(trade, 'target_price', None) is not None else None
    target = stored_target
    trail = None

    if strat == 'renko':
        brick = None
        if last_sig is not None and isinstance(last_sig.details, dict):
            try:
                brick = float(last_sig.details.get('renko_brick_size'))
            except (TypeError, ValueError):
                brick = None
        if brick and brick > 0:
            arm = float(params.get('profit_arm_bricks', 2.0))
            give = float(params.get('profit_giveback_bricks', 1.0))
            slb = float(params.get('stop_loss_bricks', 2.0))
            if stop_loss is None and slb > 0:
                stop_loss = entry + slb * brick if is_short else entry - slb * brick
            peak = float(trade.best_price) if getattr(trade, 'best_price', None) is not None else (min(px, entry) if is_short else max(px, entry))
            fav = (entry - peak) if is_short else (peak - entry)
            target = stored_target if stored_target is not None else ((entry - arm * brick) if is_short else (entry + arm * brick))
            if arm > 0 and give > 0 and fav >= arm * brick:
                trail = (peak + give * brick) if is_short else (peak - give * brick)
                target = trail
    elif strat == 'stddev':
        dev = None
        if last_sig is not None and last_sig.fast_ema is not None and last_sig.slow_ema is not None:
            d = float(last_sig.slow_ema) - float(last_sig.fast_ema)
            if d > 0:
                dev = d
        if dev and dev > 0:
            arm = float(params.get('profit_arm_sigma', 1.2))
            give = float(params.get('profit_giveback_sigma', 0.25))
            if stop_loss is None:
                sls = float(params.get('stop_loss_sigma', 1.0))
                if sls > 0:
                    stop_loss = entry + sls * dev if is_short else entry - sls * dev
            target = stored_target if stored_target is not None else ((entry - arm * dev) if is_short else (entry + arm * dev))
            peak = float(trade.best_price) if getattr(trade, 'best_price', None) is not None else (min(px, entry) if is_short else max(px, entry))
            fav = (entry - peak) if is_short else (peak - entry)
            # The profit guard arms on the favourable move from *entry*, not on the
            # (usually wider) stored target, so show the locked trail as soon as the
            # trade has travelled the (capped) arm distance in our favour.
            from trading.services.std_dev_strategy_service import ENTRY_ARM_CAP_SIGMA
            entry_arm = min(arm, ENTRY_ARM_CAP_SIGMA) if arm > 0 else 0.0
            arm_dist = entry_arm * dev
            if give > 0 and arm_dist > 0 and fav >= arm_dist:
                trail = (peak + give * dev) if is_short else (peak - give * dev)
                # An armed winner should never show a stop in the red.
                trail = min(trail, entry) if is_short else max(trail, entry)
                target = trail

    return {'stop_loss': stop_loss, 'trail': trail, 'target': target}


def api_trade_chart_view(request, trade_id: int):
    """Compact candles + entry/exit markers for a single trade card chart."""
    import bisect
    from django.core.cache import cache

    trade = get_object_or_404(
        Trade.objects.select_related("bot_config", "bot_config__account"), id=trade_id
    )
    bot = trade.bot_config
    if bot is None:
        return JsonResponse({"ok": False, "error": "Trade has no bot."}, status=404)
    interval = bot.interval or "15m"
    market = (bot.account.market if bot.account_id else "futures") or "futures"
    cache_key = f"trade-card-klines:{market}:{bot.symbol.upper()}:{interval}"
    df = cache.get(cache_key)
    if df is None:
        try:
            client = BinanceService(
                allow_env_credentials=False, demo=False, testnet=False, market=market
            )
            df = client.fetch_klines_history(
                symbol=bot.symbol, interval=interval, limit=1500
            )
        except Exception:
            try:
                df = BinanceService.for_bot(bot).fetch_klines_history(
                    symbol=bot.symbol, interval=interval, limit=1500
                )
            except Exception as exc:
                return JsonResponse({"ok": False, "error": str(exc)}, status=400)
        if df is None or len(df) < 5:
            return JsonResponse({"ok": False, "error": "Not enough candles."}, status=400)
        cache.set(cache_key, df, 120)

    from trading.trade_chart import (
        anchored_vwap_1h,
        build_renko_bricks,
        estimate_brick_size,
        rolling_vwap,
    )

    raw_df = df
    times = [int(ts.timestamp()) for ts in raw_df.index]
    entry_time = trade.entry_time
    exit_time = trade.exit_time or timezone.now()
    if entry_time is None:
        return JsonResponse({"ok": False, "error": "Trade has no entry time."}, status=400)
    entry_ts = int(entry_time.timestamp())
    exit_ts = int(exit_time.timestamp())

    entry_idx = bisect.bisect_left(times, entry_ts)
    if entry_idx >= len(times) or abs(times[entry_idx] - entry_ts) > 60 * 60:
        return JsonResponse({"ok": False, "error": "Trade is outside the candle window."}, status=200)
    exit_idx = bisect.bisect_left(times, exit_ts)
    exit_idx = min(max(entry_idx, exit_idx), len(times) - 1)

    strat = (bot.strategy_type or "").lower()
    vwap = rolling_vwap(raw_df)
    vwap_htf = anchored_vwap_1h(raw_df)
    last_sig = (
        SignalLog.objects.filter(bot_config=bot)
        .only("fast_ema", "slow_ema", "details")
        .order_by("-timestamp")
        .first()
    )

    if strat == "renko":
        brick_size = None
        if last_sig is not None and isinstance(last_sig.details, dict):
            try:
                brick_size = float(last_sig.details.get("renko_brick_size"))
            except (TypeError, ValueError):
                brick_size = None
        if not brick_size or brick_size <= 0:
            multiplier = float((bot.strategy_params or {}).get("brick_multiplier", 2.0))
            brick_size = estimate_brick_size(raw_df, multiplier)
        bricks = build_renko_bricks(raw_df, brick_size)
        if not bricks:
            return JsonResponse({"ok": False, "error": "No Renko bricks."}, status=200)
        last_sec = 0
        for brick in bricks:
            if brick["time"] <= last_sec:
                brick["time"] = last_sec + 1
            last_sec = brick["time"]
        brick_times = [b["time"] for b in bricks]
        entry_brick = bisect.bisect_left(brick_times, entry_ts)
        entry_brick = min(max(0, entry_brick), len(bricks) - 1)
        exit_brick = bisect.bisect_left(brick_times, exit_ts)
        exit_brick = min(max(entry_brick, exit_brick), len(bricks) - 1)
        start = max(0, entry_brick - 40)
        end = min(len(bricks) - 1, exit_brick + 15)
        selected = bricks[start:end + 1]
        candles = [
            {
                "time": b["time"],
                "open": float(b["open"]),
                "high": float(b["high"]),
                "low": float(b["low"]),
                "close": float(b["close"]),
            }
            for b in selected
        ]

        def _line(series):
            out = []
            for b in selected:
                value = series.iloc[b["raw_idx"]]
                if pd.isna(value):
                    continue
                out.append({"time": b["time"], "value": float(value)})
            return out

        entry_marker_time = brick_times[entry_brick]
        exit_marker_time = brick_times[exit_brick]
        kind = "renko"
    else:
        df_ha = to_heikin_ashi(raw_df)
        start = max(0, entry_idx - 60)
        end = min(len(times) - 1, exit_idx + 20)
        if end <= start:
            end = min(len(times) - 1, start + 80)
        candles = [
            {
                "time": times[i],
                "open": float(df_ha["open"].iloc[i]),
                "high": float(df_ha["high"].iloc[i]),
                "low": float(df_ha["low"].iloc[i]),
                "close": float(df_ha["close"].iloc[i]),
            }
            for i in range(start, end + 1)
        ]

        def _line(series):
            out = []
            for i in range(start, end + 1):
                value = series.iloc[i]
                if pd.isna(value):
                    continue
                out.append({"time": times[i], "value": float(value)})
            return out

        entry_marker_time = times[entry_idx]
        exit_marker_time = times[exit_idx]
        kind = "candles"

    is_short = trade.side == "SHORT"
    markers = [
        {
            "time": entry_marker_time,
            "position": "aboveBar" if is_short else "belowBar",
            "color": "#f97316" if is_short else "#3b82f6",
            "shape": "arrowDown" if is_short else "arrowUp",
            "text": "",
        }
    ]
    if trade.exit_time is not None and trade.exit_price is not None and not is_short:
        markers.append({
            "time": exit_marker_time,
            "position": "aboveBar",
            "color": "#38bdf8",
            "shape": "circle",
            "text": "",
        })
    elif trade.exit_time is not None and trade.exit_price is not None:
        markers.append({
            "time": exit_marker_time,
            "position": "belowBar",
            "color": "#fb923c",
            "shape": "circle",
            "text": "",
        })
    zones = None
    if trade.status == "OPEN":
        live_px = float(raw_df["close"].iloc[-1])
        levels = _open_trade_levels(bot, trade, live_px, last_sig)
        zones = {
            "entry": float(trade.entry_price),
            "stop": float(levels["stop_loss"]) if levels.get("stop_loss") is not None else None,
            "target": float(levels["target"]) if levels.get("target") is not None else None,
            "entry_time": entry_marker_time,
            "side": trade.side,
        }
    return JsonResponse({
        "ok": True,
        "kind": kind,
        "candles": candles,
        "markers": markers,
        "lines": {
            "vwap": _line(vwap),
            "vwap_1h": _line(vwap_htf),
        },
        "zones": zones,
    })


def api_status_view(request):
    """Public JSON API returning accounts, live Binance prices, balances, chart series, and DB state."""
    include_chart = request.GET.get('chart', '1') != '0'
    account_id = _resolve_account_id(request)
    requested_bot_id = request.GET.get('bot_id')

    accounts = list(TradingAccount.objects.all().order_by('id'))
    bot_qs = BotConfig.objects.select_related('account').order_by('account_id', 'id')
    trade_qs = Trade.objects.select_related('bot_config', 'bot_config__account').order_by('-entry_time')
    signal_qs = SignalLog.objects.select_related('bot_config', 'bot_config__account').order_by('-timestamp')

    if account_id is not None:
        bot_qs = bot_qs.filter(account_id=account_id)
        trade_qs = trade_qs.filter(bot_config__account_id=account_id)
        signal_qs = signal_qs.filter(bot_config__account_id=account_id)

    bots = list(bot_qs)

    client_cache: dict[object, BinanceService] = {}
    price_cache: dict[tuple, float | None] = {}
    balance_cache: dict[tuple, dict] = {}
    account_usdt_cache: dict[int, float | None] = {}
    market_errors: list[str] = []

    def get_client_for_bot(bot: BotConfig) -> BinanceService:
        key = bot.account_id if bot.account_id is not None else "default"
        if key not in client_cache:
            client_cache[key] = BinanceService.for_bot(bot)
        return client_cache[key]

    failed_accounts: set[object] = set()
    bots_data = []
    for bot in bots:
        binance = get_client_for_bot(bot)
        sym = bot.symbol
        env_key = (binance.demo, binance.testnet, binance.market, sym)

        if env_key not in price_cache:
            try:
                price_cache[env_key] = binance.get_ticker_price(sym)
            except Exception as exc:
                price_cache[env_key] = None
                market_errors.append(f"{sym}: {exc}")

        acct_err_key = bot.account_id if bot.account_id is not None else "default"
        bal_key = (bot.account_id, sym)
        if bal_key not in balance_cache:
            if acct_err_key in failed_accounts:
                balance_cache[bal_key] = {"usdt": None, "asset": None}
            else:
                try:
                    bal = binance.get_account_balances(sym)
                    balance_cache[bal_key] = bal
                    if bot.account_id is not None and bal.get("usdt") is not None:
                        account_usdt_cache[bot.account_id] = bal["usdt"]
                except Exception as exc:
                    balance_cache[bal_key] = {"usdt": None, "asset": None}
                    failed_accounts.add(acct_err_key)
                    market_errors.append(f"{bot.account.name if bot.account_id else 'Default'}: {exc}")

        live_price = price_cache[env_key]
        balances = balance_cache[bal_key]
        open_trade = Trade.objects.filter(bot_config=bot, status='OPEN').first()

        open_pos_data = None
        if open_trade:
            qty = float(open_trade.quantity)
            cost = float(open_trade.cost)
            entry_price = float(open_trade.entry_price)
            if live_price is not None:
                current_val = qty * live_price
                if open_trade.side == 'SHORT':
                    unrealized_pnl = (entry_price - live_price) * qty
                else:
                    unrealized_pnl = current_val - cost
                unrealized_pnl_pct = (unrealized_pnl / cost * 100.0) if cost else 0.0
            else:
                current_val = cost
                unrealized_pnl = 0.0
                unrealized_pnl_pct = 0.0

            last_sig = (
                SignalLog.objects.filter(bot_config=bot)
                .only('fast_ema', 'slow_ema', 'details')
                .order_by('-timestamp')
                .first()
            )
            levels = _open_trade_levels(bot, open_trade, live_price, last_sig)
            open_pos_data = {
                'trade_id': open_trade.id,
                'side': open_trade.side,
                'entry_price': entry_price,
                'quantity': qty,
                'cost': cost,
                'current_value': round(current_val, 2),
                'unrealized_pnl': round(unrealized_pnl, 2),
                'unrealized_pnl_pct': round(unrealized_pnl_pct, 2),
                'entry_time': open_trade.entry_time.isoformat(),
                'stop_price': float(open_trade.stop_price) if open_trade.stop_price is not None else None,
                'stop_loss': round(levels['stop_loss'], 4) if levels['stop_loss'] is not None else None,
                'trail': round(levels['trail'], 4) if levels['trail'] is not None else None,
                'target': round(levels['target'], 4) if levels['target'] is not None else None,
            }

        session_open = _session_open_price(binance, env_key, sym) if live_price is not None else None
        if live_price is not None and session_open:
            session_change_pct = round((live_price - session_open) / session_open * 100.0, 2)
        else:
            session_change_pct = None

        # Latest Renko brick size (price per brick) for the bots table.
        brick_size = None
        if (bot.strategy_type or '').lower() == 'renko':
            last_sig = SignalLog.objects.filter(bot_config=bot).order_by('-timestamp').only('details').first()
            if last_sig and isinstance(last_sig.details, dict):
                raw_brick = last_sig.details.get('renko_brick_size')
                if raw_brick is not None:
                    try:
                        brick_size = float(raw_brick)
                    except (TypeError, ValueError):
                        brick_size = None

        bots_data.append({
            'id': bot.id,
            'account_id': bot.account_id,
            'account_name': bot.account.name if bot.account_id else "Default (.env)",
            'account_env': bot.account.environment if bot.account_id else ("DEMO" if binance.demo else ("TESTNET" if binance.testnet else "LIVE")),
            'account_market': bot.account.market if bot.account_id else binance.market,
            'account_active': bot.account.is_active if bot.account_id else True,
            'name': bot.name,
            'symbol': bot.symbol,
            'interval': bot.interval,
            'lookback': bot.lookback,
            'strategy_type': bot.strategy_type,
            'strategy_params': dict(bot.strategy_params or {}),
            'fast_ema': bot.fast_ema_period,
            'slow_ema': bot.slow_ema_period,
            'vslow_ema': bot.vslow_ema_period,
            'order_amount_usdt': float(bot.order_amount_usdt),
            'order_qty': float(bot.order_qty) if bot.order_qty is not None else None,
            'current_cash': float(bot.current_cash),
            'mode': bot.mode,
            'mirror_to_demo': bot.mirror_to_demo,
            'execute_live': bot.execute_live,
            'is_active': bot.is_active,
            'live_price': live_price,
            'session_open_price': session_open,
            'session_change_pct': session_change_pct,
            'brick_size': brick_size,
            'real_usdt_balance': balances['usdt'],
            'real_asset_balance': balances['asset'],
            'has_open_position': open_trade is not None,
            'open_position': open_pos_data,
            'last_run_at': bot.last_run_at.isoformat() if bot.last_run_at else None,
        })

    # Build accounts summary (fetch USDT balance once per account if not yet cached)
    accounts_data = []
    for acct in accounts:
        if (
            acct.id not in account_usdt_cache
            and acct.id not in failed_accounts
            and acct.environment != "PAPER"
            and acct.has_credentials
        ):
            try:
                acct_client = client_cache.get(acct.id) or BinanceService.from_account(acct)
                client_cache[acct.id] = acct_client
                bal = acct_client.get_account_balances("BTCUSDT")
                account_usdt_cache[acct.id] = bal.get("usdt")
            except Exception as exc:
                account_usdt_cache[acct.id] = None
                failed_accounts.add(acct.id)
                market_errors.append(f"{acct.name}: {exc}")

        accounts_data.append({
            'id': acct.id,
            'name': acct.name,
            'slug': acct.slug,
            'environment': acct.environment,
            'market': acct.market,
            'leverage': acct.leverage,
            'portfolio_margin': acct.portfolio_margin,
            'is_active': acct.is_active,
            'masked_api_key': acct.masked_api_key,
            'masked_demo_api_key': acct.masked_demo_api_key,
            'masked_live_api_key': acct.masked_live_api_key,
            'has_credentials': acct.has_credentials,
            'has_demo_credentials': acct.has_demo_credentials,
            'has_live_credentials': acct.has_live_credentials,
            'usdt_balance': account_usdt_cache.get(acct.id),
            'bots_active': acct.bots.filter(is_active=True).count(),
            'bots_total': acct.bots.count(),
            'last_health_status': acct.last_health_status,
            'last_health_message': acct.last_health_message,
            'last_checked_at': acct.last_checked_at.isoformat() if acct.last_checked_at else None,
        })

    primary_bot = None
    if requested_bot_id:
        try:
            req_id = int(requested_bot_id)
            primary_bot = next((b for b in bots if b.id == req_id), None)
        except ValueError:
            primary_bot = None
    if primary_bot is None:
        primary_bot = next((b for b in bots if b.is_active), bots[0] if bots else None)

    chart_data = None
    if include_chart and primary_bot is not None:
        try:
            primary_binance = get_client_for_bot(primary_bot)
            raw_df = primary_binance.fetch_klines(
                symbol=primary_bot.symbol,
                interval=primary_bot.interval,
                lookback=primary_bot.lookback,
            )
            raw_df = to_heikin_ashi(raw_df)
            strat = getattr(primary_bot, 'strategy_type', 'ema') or 'ema'
            s_params = getattr(primary_bot, 'strategy_params', None) or {}
            recent_for_markers = Trade.objects.filter(
                bot_config=primary_bot,
                symbol=primary_bot.symbol,
            ).order_by('-entry_time')[:20]
            markers = [
                {
                    'id': tr.id,
                    'side': tr.side,
                    'entry_time': tr.entry_time.isoformat(),
                    'entry_price': float(tr.entry_price),
                    'exit_time': tr.exit_time.isoformat() if tr.exit_time else None,
                    'exit_price': float(tr.exit_price) if tr.exit_price is not None else None,
                }
                for tr in recent_for_markers
            ]

            if strat == 'renko' and len(raw_df) >= 20:
                from trading.services.renko_strategy_service import RenkoStrategyService
                df = RenkoStrategyService.prepare_dataframe(
                    raw_df,
                    renko_timeframe=str(s_params.get('renko_timeframe', '3min')),
                    brick_multiplier=float(s_params.get('brick_multiplier', 2.0)),
                    entry_bricks=int(s_params.get('entry_bricks', 2)),
                    exit_bricks=int(s_params.get('exit_bricks', 2)),
                    htf_vwap_timeframe=str(s_params.get('htf_vwap_timeframe', '15min')),
                    htf_vwap_window=int(s_params.get('htf_vwap_window', 18)),
                    entry_vwap_window=int(s_params.get('entry_vwap_window', 18)),
                ).tail(120)
                chart_data = {
                    'bot_id': primary_bot.id,
                    'strategy': 'renko',
                    'account_name': primary_bot.account.name if primary_bot.account_id else "Default",
                    'market': primary_binance.market,
                    'symbol': primary_bot.symbol,
                    'interval': primary_bot.interval,
                    'timestamps': [ts.isoformat() for ts in df.index],
                    'unix_times': [int(ts.timestamp()) for ts in df.index],
                    'open': [float(v) for v in df['open']],
                    'high': [float(v) for v in df['high']],
                    'low': [float(v) for v in df['low']],
                    'close': [float(v) for v in df['close']],
                    'stddev_bands': {
                        'middle': [float(v) for v in df['vwap']],
                        'vwap': [float(v) for v in df['vwap']],
                        'vwap_1h': [float(v) for v in df['vwap_1h']],
                    },
                    'slope_series': [str(v) for v in df['slope']],
                    'pivots': [],
                    'renko_brick_size': float(df.attrs.get('renko_brick_size') or 0.0),
                    'renko_init': {
                        'low': float(df['renko_low'].iloc[0]),
                        'high': float(df['renko_high'].iloc[0]),
                        'dir': int(df['renko_dir'].iloc[0]),
                    } if len(df) > 0 and 'renko_low' in df.columns else None,
                    'trade_markers': markers,
                }
            elif strat == 'stddev' and len(raw_df) >= 20:
                from trading.services.std_dev_strategy_service import StdDevStrategyService
                df = StdDevStrategyService.prepare_dataframe(
                    raw_df,
                    deviation_factor=float(s_params.get('deviation_factor', 1.4)),
                    chunk_size=int(s_params.get('chunk_size', 500)),
                    rolling=bool(s_params.get('rolling', True)),
                    min_degree=float(s_params.get('min_degree', 45.0)),
                    use_slope=bool(s_params.get('use_slope', True)),
                    slope_lookback=int(s_params.get('slope_lookback', 50)),
                    entry_vwap_window=int(s_params.get('entry_vwap_window', 21)),
                    exit_vwap_window=int(s_params.get('exit_vwap_window', 9)),
                    entry_confirm_bars=int(s_params.get('entry_confirm_bars', 1)),
                    exit_confirm_bars=int(s_params.get('exit_confirm_bars', 1)),
                    exit_body_multiplier=float(s_params.get('exit_body_multiplier', 0.75)),
                    htf_vwap_timeframe=str(s_params.get('htf_vwap_timeframe', '1h')),
                    vwap_state_entry=bool(s_params.get('vwap_state_entry', False)),
                    use_adx=bool(s_params.get('use_adx', False)),
                    adx_threshold=float(s_params.get('adx_threshold', 20.0)),
                    adx_period=int(s_params.get('adx_period', 14)),
                    entry_buffer_sigma=float(s_params.get('entry_buffer_sigma', 0.0)),
                    band_cross_sigma=float(s_params.get('band_cross_sigma', 0.0)),
                ).tail(120)
                chart_pivots = []
                chart_data = {
                    'bot_id': primary_bot.id,
                    'strategy': 'stddev',
                    'account_name': primary_bot.account.name if primary_bot.account_id else "Default",
                    'market': primary_binance.market,
                    'symbol': primary_bot.symbol,
                    'interval': primary_bot.interval,
                    'fast_period': int(s_params.get('chunk_size', 500)),
                    'slow_period': int(s_params.get('chunk_size', 500)),
                    'vslow_period': int(s_params.get('chunk_size', 500)),
                    'deviation_factor': float(s_params.get('deviation_factor', 1.4)),
                    'timestamps': [ts.isoformat() for ts in df.index],
                    'unix_times': [int(ts.timestamp()) for ts in df.index],
                    'open': [float(v) for v in df['open']],
                    'high': [float(v) for v in df['high']],
                    'low': [float(v) for v in df['low']],
                    'close': [float(v) for v in df['close']],
                    'fast_ema': [float(v) for v in df['middle']],
                    'slow_ema': [float(v) for v in df['upper']],
                    'vslow_ema': [float(v) for v in df['lower']],
                    'fast_std': {
                        'u05': [float(v) for v in df['upper']],
                        'l05': [float(v) for v in df['lower']],
                        'u10': [float(v) for v in df['uppertwo']],
                        'l10': [float(v) for v in df['lowertwo']],
                    },
                    'stddev_bands': {
                        'middle': [float(v) for v in df['middle']],
                        'upper': [float(v) for v in df['upper']],
                        'lower': [float(v) for v in df['lower']],
                        'uppertwo': [float(v) for v in df['uppertwo']],
                        'lowertwo': [float(v) for v in df['lowertwo']],
                        'upperthree': [float(v) for v in df['upperthree']],
                        'lowerthree': [float(v) for v in df['lowerthree']],
                        'vwap': [float(v) for v in df['vwap']],
                        'exit_vwap': [float(v) for v in df['exit_vwap']],
                        'vwap_1h': [float(v) for v in df['vwap_1h']] if 'vwap_1h' in df.columns else [float(v) for v in df['vwap']],
                        'slope': str(df['slope'].iloc[-1]) if len(df) > 0 else 'positive',
                        'degree': round(float(df['degree'].iloc[-1]), 1) if len(df) > 0 else 0.0,
                    },
                    'stddev_diff': [float(c - m) for c, m in zip(df['close'], df['middle'])],
                    'slope_series': [str(v) for v in df['slope']],
                    'pivots': chart_pivots,
                    'renko_brick_size': float(df.attrs.get('renko_brick_size') or 0.0),
                    'renko_init': {
                        'low': float(df['renko_low'].iloc[0]),
                        'high': float(df['renko_high'].iloc[0]),
                        'dir': int(df['renko_dir'].iloc[0]),
                    } if len(df) > 0 and 'renko_low' in df.columns else None,
                    'trade_markers': markers,
                }
            elif strat in ('vwap', 'vwap_both') and len(raw_df) >= 31:
                from trading.services.vwap_strategy_service import VwapStrategyService
                vwap_win = int(s_params.get('vwap_window', 21))
                df = VwapStrategyService.prepare_dataframe(
                    raw_df,
                    vwap_window=vwap_win,
                    deviation_factor=float(s_params.get('deviation_factor', 0.3)),
                ).tail(120)
                chart_data = {
                    'bot_id': primary_bot.id,
                    'strategy': 'vwap',
                    'account_name': primary_bot.account.name if primary_bot.account_id else "Default",
                    'market': primary_binance.market,
                    'symbol': primary_bot.symbol,
                    'interval': primary_bot.interval,
                    'fast_period': vwap_win,
                    'slow_period': vwap_win,
                    'vslow_period': vwap_win,
                    'timestamps': [ts.isoformat() for ts in df.index],
                    'unix_times': [int(ts.timestamp()) for ts in df.index],
                    'open': [float(v) for v in df['open']],
                    'high': [float(v) for v in df['high']],
                    'low': [float(v) for v in df['low']],
                    'close': [float(v) for v in df['close']],
                    'fast_ema': [float(v) if not pd.isna(v) else float(c) for v, c in zip(df['vwap'], df['close'])],
                    'slow_ema': [float(v) for v in df['middle']],
                    'vslow_ema': [float(v) for v in df['lower']],
                    'vwap_upper': [float(v) for v in df['upper']],
                    'vwap_spread': [float(v) if not pd.isna(v) else 0.0 for v in df['spread']],
                    'vwap_smooth_spread': [float(v) if not pd.isna(v) else 0.0 for v in df['smooth_spread']],
                    'vwap_cmin': [float(v) if not pd.isna(v) else None for v in df['cmin']],
                    'vwap_cmax': [float(v) if not pd.isna(v) else None for v in df['cmax']],
                    'trade_markers': markers,
                }
            else:
                df = StrategyService.calculate_emas(
                    raw_df,
                    fast_period=primary_bot.fast_ema_period,
                    slow_period=primary_bot.slow_ema_period,
                    vslow_period=primary_bot.vslow_ema_period,
                ).tail(120)
                rsi_sr = StrategyService.calculate_rsi_sr(raw_df, tail_n=len(df))
                fast_col = f"EMA_{primary_bot.fast_ema_period}"
                slow_col = f"EMA_{primary_bot.slow_ema_period}"

                chart_data = {
                    'bot_id': primary_bot.id,
                    'account_name': primary_bot.account.name if primary_bot.account_id else "Default",
                    'market': primary_binance.market,
                    'symbol': primary_bot.symbol,
                    'interval': primary_bot.interval,
                    'fast_period': primary_bot.fast_ema_period,
                    'slow_period': primary_bot.slow_ema_period,
                    'vslow_period': primary_bot.vslow_ema_period,
                    'timestamps': [ts.isoformat() for ts in df.index],
                    'unix_times': [int(ts.timestamp()) for ts in df.index],
                    'open': [float(v) for v in df['open']],
                    'high': [float(v) for v in df['high']],
                    'low': [float(v) for v in df['low']],
                    'close': [float(v) for v in df['close']],
                    'fast_ema': [float(v) for v in df[fast_col]],
                    'slow_ema': [float(v) for v in df[slow_col]],
                    'vslow_ema': [float(v) for v in df['EMA_VSLOW']],
                    'fast_std': {
                        'u05': [float(v) for v in df['EMA_STD_05_UP']],
                        'l05': [float(v) for v in df['EMA_STD_05_DN']],
                        'u10': [float(v) for v in df['EMA_STD_10_UP']],
                        'l10': [float(v) for v in df['EMA_STD_10_DN']],
                    },
                    'rsi_sr': rsi_sr,
                    'trade_markers': markers,
                }
        except Exception as exc:
            market_errors.append(f"Chart ({primary_bot.symbol}): {exc}")

    primary_client = get_client_for_bot(primary_bot) if primary_bot else BinanceService()
    scope_bot = request.GET.get('scope') == 'bot' and primary_bot is not None
    if scope_bot:
        trade_qs = trade_qs.filter(bot_config=primary_bot)
        signal_qs = signal_qs.filter(bot_config=primary_bot)

    recent_trades = [
        {
            'id': t.id,
            'account_name': t.bot_config.account.name if t.bot_config and t.bot_config.account_id else "Default",
            'symbol': t.symbol,
            'status': t.status,
            'side': t.side,
            'entry_time': timezone.localtime(t.entry_time).isoformat(),
            'entry_price': float(t.entry_price),
            'quantity': float(t.quantity),
            'cost': float(t.cost),
            'exit_time': timezone.localtime(t.exit_time).isoformat() if t.exit_time else None,
            'exit_price': float(t.exit_price) if t.exit_price is not None else None,
            'pnl': float(t.pnl) if t.pnl is not None else None,
            'pnl_pct': float(t.pnl_pct) if t.pnl_pct is not None else None,
            'stop_price': float(t.stop_price) if t.stop_price is not None else None,
            'target_price': float(t.target_price) if t.target_price is not None else None,
            'is_win': t.is_win,
            'notes': t.notes,
            'article_url': _trade_article_url(t),
        }
        for t in trade_qs[:500]
    ]

    recent_signals = [
        {
            'id': s.id,
            'account_name': s.bot_config.account.name if s.bot_config and s.bot_config.account_id else "Default",
            'timestamp': timezone.localtime(s.timestamp).isoformat(),
            'close_timestamp': timezone.localtime(
                s.timestamp + _interval_timedelta(s.bot_config.interval if s.bot_config else '5m')
            ).isoformat(),
            'symbol': s.symbol,
            'signal': s.signal_type,
            'strategy': (s.bot_config.strategy_type if s.bot_config else 'ema'),
            'price': float(s.price),
            'fast_ema': float(s.fast_ema) if s.fast_ema is not None else None,
            'slow_ema': float(s.slow_ema) if s.slow_ema is not None else None,
            'details': s.details or {},
            'executed': s.executed,
            'message': s.message,
        }
        for s in signal_qs[:500]
    ]
    recent_signals.sort(key=lambda s: (s['close_timestamp'], s['id']), reverse=True)

    # Deduplicate market error summary while preserving order
    unique_errors = list(dict.fromkeys(market_errors))

    exchange_positions = []
    exchange_positions_ok = False
    if account_id is not None and account_id in client_cache and account_id not in failed_accounts:
        try:
            pos_client = client_cache[account_id]
            pos_list = pos_client.get_exchange_positions()
            if isinstance(pos_list, list):
                exchange_positions = pos_list
                exchange_positions_ok = bool(getattr(pos_client, 'is_authenticated', False))
        except Exception:
            exchange_positions = []
            exchange_positions_ok = False

    return JsonResponse({
        'ok': True,
        'selected_account_id': account_id,
        'primary_bot_id': primary_bot.id if primary_bot else None,
        'binance_authenticated': primary_client.is_authenticated,
        'binance_testnet': primary_client.is_demo,
        'market_error': " | ".join(unique_errors) if unique_errors else None,
        'kpis': _compute_kpis(account_id=account_id, bot_id=primary_bot.id if scope_bot else None),
        'accounts': accounts_data,
        'bots': bots_data,
        'exchange_positions': exchange_positions,
        'exchange_positions_ok': exchange_positions_ok,
        'total_trades': trade_qs.count(),
        'total_signals': signal_qs.count(),
        'recent_trades': recent_trades,
        'recent_signals': recent_signals,
        'chart': chart_data,
    })


@require_POST
def api_backtest_view(request):
    """Run an on-demand strategy backtest with user-supplied EMA, Qty, and Symbol parameters."""
    try:
        payload = _parse_json_or_post(request)
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON payload.'}, status=400)

    symbol = str(payload.get('symbol', 'BTCUSDT')).strip().upper()
    interval = str(payload.get('interval', '15m')).strip()
    if not symbol or not symbol.isalnum():
        return JsonResponse({'ok': False, 'error': 'Symbol must be alphanumeric like BTCUSDT.'}, status=400)
    if interval not in {k for k, _ in BotConfig.INTERVAL_CHOICES}:
        return JsonResponse({'ok': False, 'error': f'Invalid interval: {interval}.'}, status=400)

    try:
        fast_ema = int(payload.get('fast_ema_period', 9))
        slow_ema = int(payload.get('slow_ema_period', 21))
        vslow_ema = int(payload.get('vslow_ema_period', 50))
        qty = float(payload.get('qty', 1.0))
        fee_pct = float(payload.get('fee_pct', 0.05)) / 100.0
    except (ValueError, TypeError):
        return JsonResponse({'ok': False, 'error': 'EMA periods, qty, and fee must be valid numbers.'}, status=400)

    if fast_ema < 2 or slow_ema <= fast_ema or vslow_ema < 2:
        return JsonResponse({'ok': False, 'error': 'Ensure Fast >= 2, Slow > Fast, and VSlow >= 2.'}, status=400)
    if qty <= 0:
        return JsonResponse({'ok': False, 'error': 'Qty must be greater than 0.'}, status=400)

    try:
        from trading.services.vwap_strategy_service import VwapStrategyService
        from trading.services.std_dev_strategy_service import StdDevStrategyService
        strategy = str(payload.get('strategy', 'ema')).strip().lower()
        # Backtests must use real market data, not the demo/testnet execution feed.
        analysis_client = BinanceService(
            allow_env_credentials=False,
            demo=False,
            testnet=False,
            market='futures',
        )
        raw_df = analysis_client.fetch_klines(symbol=symbol, interval=interval)
        chart_len = max(120, len(raw_df))
        if strategy in ('vwap', 'vwap_both'):
            vwap_window = max(2, int(payload.get('vwap_window', 21)))
            dev_factor = float(payload.get('deviation_factor', 0.3))
            tp_pct = float(payload.get('tp_pct', 1.0)) / 100.0
            sl_pct = float(payload.get('sl_pct', 0.3)) / 100.0
            result = VwapStrategyService.run_backtest(
                raw_df,
                symbol=symbol,
                vwap_window=vwap_window,
                deviation_factor=dev_factor,
                takeprofit_pct=tp_pct,
                stoploss_pct=sl_pct,
                qty=qty,
                fee_pct=max(0.0, fee_pct),
                allow_short=(strategy == 'vwap_both'),
                chart_tail_n=chart_len,
            )
        elif strategy == 'renko':
            from trading.services.renko_strategy_service import RenkoStrategyService
            df_1m = None
            try:
                df_1m = BinanceService(allow_env_credentials=False, demo=False, testnet=False, market=market).fetch_klines_history(symbol=symbol, interval='1m', limit=1500)
            except Exception:
                df_1m = None
            result = RenkoStrategyService.run_backtest(
                df,
                symbol=symbol,
                renko_timeframe=str(payload.get('renko_timeframe', '3min')),
                brick_multiplier=max(0.2, float(payload.get('brick_multiplier', 2.0))),
                entry_bricks=max(1, int(payload.get('entry_bricks', 2))),
                exit_bricks=max(1, int(payload.get('exit_bricks', 2))),
                htf_vwap_timeframe=str(payload.get('htf_vwap_timeframe', '15min')),
                htf_vwap_window=max(1, int(payload.get('htf_vwap_window', 18))),
                entry_vwap_window=max(1, int(payload.get('entry_vwap_window', 18))),
                tp_atr_mult=max(0.0, float(payload.get('tp_atr_mult', 0.0))),
                sl_atr_mult=max(0.0, float(payload.get('sl_atr_mult', 0.0))),
                breakeven_wait_min=max(0, int(payload.get('breakeven_wait_min', 0))),
                breakeven_min_bricks=max(0.0, float(payload.get('breakeven_min_bricks', 0.25))),
                stop_loss_bricks=max(0.0, float(payload.get('stop_loss_bricks', 2.0))),
                profit_arm_bricks=max(0.0, float(payload.get('profit_arm_bricks', 2.0))),
                profit_giveback_bricks=max(0.0, float(payload.get('profit_giveback_bricks', 1.0))),
                max_entry_dist_bricks=max(0.0, float(payload.get('max_entry_dist_bricks', 0.0))),
                qty=qty,
                fee_pct=max(0.0, fee_pct),
                chart_tail_n=chart_len,
                df_1m=df_1m,
            )
        elif strategy == 'stddev':
            chunk_size = max(20, int(payload.get('chunk_size', 500)))
            dev_factor = float(payload.get('deviation_factor', 1.4))
            min_degree = float(payload.get('min_degree', 45.0))
            raw_use_slope = payload.get('use_slope', True)
            use_slope = raw_use_slope if isinstance(raw_use_slope, bool) else str(raw_use_slope).strip().lower() in ('1', 'true', 'yes')
            raw_rolling = payload.get('rolling', True)
            rolling = raw_rolling if isinstance(raw_rolling, bool) else str(raw_rolling).strip().lower() in ('1', 'true', 'yes', 'rolling')
            profit_lock_sigma = max(0.0, float(payload.get('profit_lock_sigma', 1.25)))
            profit_lock_gap_sigma = max(0.0, float(payload.get('profit_lock_gap_sigma', 0.75)))
            profit_arm_sigma = max(0.0, float(payload.get('profit_arm_sigma', 1.2)))
            profit_giveback_sigma = max(0.0, float(payload.get('profit_giveback_sigma', 0.25)))
            exit_trend_gate = max(0, min(5, int(payload.get('exit_trend_gate', 1))))
            stop_loss_sigma = max(0.0, float(payload.get('stop_loss_sigma', 1.0)))
            trail_sigma = max(0.1, float(payload.get('trail_sigma', 1.0)))
            slope_decay_deg = max(0.0, float(payload.get('slope_decay_deg', 20.0)))
            raw_mid_confirm = payload.get('slope_exit_mid_confirm', True)
            slope_exit_mid_confirm = (
                raw_mid_confirm if isinstance(raw_mid_confirm, bool)
                else str(raw_mid_confirm).strip().lower() in ('1', 'true', 'yes')
            )
            slope_lookback = max(10, min(500, int(payload.get('slope_lookback', 50))))
            entry_vwap_window = max(1, min(500, int(payload.get('entry_vwap_window', 21))))
            exit_vwap_window = max(1, min(500, int(payload.get('exit_vwap_window', 9))))
            entry_confirm_bars = max(0, min(5, int(payload.get('entry_confirm_bars', 1))))
            exit_confirm_bars = max(0, min(5, int(payload.get('exit_confirm_bars', 1))))
            exit_body_multiplier = max(0.1, float(payload.get('exit_body_multiplier', 0.75)))
            result = StdDevStrategyService.run_backtest(
                raw_df,
                symbol=symbol,
                deviation_factor=dev_factor,
                chunk_size=chunk_size,
                rolling=rolling,
                min_degree=min_degree,
                use_slope=use_slope,
                slope_lookback=slope_lookback,
                entry_vwap_window=entry_vwap_window,
                exit_vwap_window=exit_vwap_window,
                entry_confirm_bars=entry_confirm_bars,
                exit_confirm_bars=exit_confirm_bars,
                exit_body_multiplier=exit_body_multiplier,
                htf_vwap_timeframe=str(payload.get('htf_vwap_timeframe', '1h')),
                vwap_state_entry=bool(payload.get('vwap_state_entry', False)),
                use_adx=bool(payload.get('use_adx', False)),
                adx_threshold=float(payload.get('adx_threshold', 20.0)),
                adx_period=int(payload.get('adx_period', 14)),
                entry_buffer_sigma=float(payload.get('entry_buffer_sigma', 0.0)),
                band_cross_sigma=float(payload.get('band_cross_sigma', 0.0)),
                profit_lock_sigma=profit_lock_sigma,
                profit_lock_gap_sigma=profit_lock_gap_sigma,
                profit_arm_sigma=profit_arm_sigma,
                profit_giveback_sigma=profit_giveback_sigma,
                exit_trend_gate=exit_trend_gate,
                stop_loss_sigma=stop_loss_sigma,
                trail_sigma=trail_sigma,
                slope_decay_deg=slope_decay_deg,
                slope_exit_mid_confirm=slope_exit_mid_confirm,
                qty=qty,
                fee_pct=max(0.0, fee_pct),
                chart_tail_n=chart_len,
            )
        else:
            result = StrategyService.run_backtest(
                raw_df,
                symbol=symbol,
                fast_period=fast_ema,
                slow_period=slow_ema,
                vslow_period=vslow_ema,
                qty=qty,
                fee_pct=max(0.0, fee_pct),
                chart_tail_n=chart_len,
            )
        result['chart']['interval'] = interval
        return JsonResponse({'ok': True, **result})
    except Exception as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)


@require_POST
def api_bot_simulate_view(request, bot_id: int):
    """Run the full 3D simulation/backtest using one bot's saved strategy settings.

    The request body may contain ``{"params": {...}}`` to override the saved
    strategy parameters, quantity, and timeframe for this run only.
    """
    bot = get_object_or_404(BotConfig.objects.select_related('account'), id=bot_id)
    raw_body = request.body
    body = {}
    if raw_body:
        try:
            parsed = json.loads(raw_body.decode('utf-8'))
            if isinstance(parsed, dict):
                body = parsed
        except (ValueError, UnicodeDecodeError):
            body = request.POST.dict() if request.POST else {}
    if not isinstance(body, dict):
        body = {}
    overrides = body.get('params') if isinstance(body.get('params'), dict) else {}
    remove_params = body.get('remove_params')
    if not isinstance(remove_params, list):
        remove_params = []
    remove_params = [str(k) for k in remove_params if isinstance(k, str)]

    valid_intervals = {k for k, _ in BotConfig.INTERVAL_CHOICES}
    interval = str(overrides.get('interval') or body.get('interval') or bot.interval)
    if interval not in valid_intervals:
        interval = bot.interval

    def pick_float(key, default):
        raw = overrides.get(key)
        if raw is None or raw == '':
            return default
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default

    def pick_int(key, default):
        raw = overrides.get(key)
        if raw is None or raw == '':
            return default
        try:
            return int(float(raw))
        except (TypeError, ValueError):
            return default

    def pick_bool(key, default):
        raw = overrides.get(key)
        if raw is None or raw == '':
            return default
        return _parse_bool(raw, default)

    try:
        analysis_client = BinanceService(
            allow_env_credentials=False,
            demo=False,
            testnet=False,
            market='futures',
        )
        # Match the live bot's candle window (see _trades_replay_payload) so the
        # adaptive Renko brick size is the same as the one used for live trading.
        sim_strat = (bot.strategy_type or 'ema').lower()
        fetch_limit = 1500 if sim_strat == 'renko' else 10000
        df = analysis_client.fetch_klines_history(symbol=bot.symbol, interval=interval, limit=fetch_limit)
        if len(df) < 20:
            return JsonResponse({'ok': False, 'error': 'Not enough candles to run the simulation.'}, status=400)

        params = dict(bot.strategy_params or {})
        for key in remove_params:
            params.pop(key, None)
        strat = (bot.strategy_type or 'ema').lower()
        last_close = float(df['close'].iloc[-1]) if len(df) else 0.0
        qty = pick_float('qty', 0.0)
        if qty <= 0:
            if (bot.symbol or '').upper() == 'BTCUSDT':
                qty = 1.0
            else:
                qty = (
                    float(bot.order_qty) if bot.order_qty
                    else ((float(bot.order_amount_usdt) / last_close) if last_close else 1.0)
                )
        fee_pct = float(bot.fee_pct)
        chart_len = len(df)

        if strat == 'renko':
            from trading.services.renko_strategy_service import RenkoStrategyService
            from trading.services import volatility as _vol
            try:
                _vs = _vol.vol_stop_distance(bot.symbol, binance=client) or 0.0
            except Exception:
                _vs = 0.0
            df_1m = None
            try:
                df_1m = client.fetch_klines_history(symbol=bot.symbol, interval='1m', limit=1500)
            except Exception:
                df_1m = None
            result = RenkoStrategyService.run_backtest(
                df,
                symbol=bot.symbol,
                renko_timeframe=str(params.get('renko_timeframe', '3min')),
                brick_multiplier=max(0.2, pick_float('brick_multiplier', float(params.get('brick_multiplier', 2.0)))),
                entry_bricks=max(1, pick_int('entry_bricks', int(params.get('entry_bricks', 2)))),
                exit_bricks=max(1, pick_int('exit_bricks', int(params.get('exit_bricks', 2)))),
                htf_vwap_timeframe=str(params.get('htf_vwap_timeframe', '15min')),
                htf_vwap_window=max(1, pick_int('htf_vwap_window', int(params.get('htf_vwap_window', 18)))),
                entry_vwap_window=max(1, pick_int('entry_vwap_window', int(params.get('entry_vwap_window', 18)))),
                tp_atr_mult=max(0.0, pick_float('tp_atr_mult', float(params.get('tp_atr_mult', 0.0)))),
                sl_atr_mult=max(0.0, pick_float('sl_atr_mult', float(params.get('sl_atr_mult', 0.0)))),
                breakeven_wait_min=max(0, pick_int('breakeven_wait_min', int(params.get('breakeven_wait_min', 0)))),
                breakeven_min_bricks=max(0.0, pick_float('breakeven_min_bricks', float(params.get('breakeven_min_bricks', 0.25)))),
                stop_loss_bricks=max(0.0, pick_float('stop_loss_bricks', float(params.get('stop_loss_bricks', 2.0)))),
                profit_arm_bricks=max(0.0, pick_float('profit_arm_bricks', float(params.get('profit_arm_bricks', 2.0)))),
                profit_giveback_bricks=max(0.0, pick_float('profit_giveback_bricks', float(params.get('profit_giveback_bricks', 1.0)))),
                max_entry_dist_bricks=max(0.0, pick_float('max_entry_dist_bricks', float(params.get('max_entry_dist_bricks', 0.0)))),
                vol_stop_distance=_vs,
                qty=qty,
                fee_pct=fee_pct,
                chart_tail_n=chart_len,
                df_1m=df_1m,
            )
        elif strat == 'stddev':
            from trading.services.std_dev_strategy_service import StdDevStrategyService
            from trading.services import volatility as _vol
            try:
                _mv = _vol.daily_move_points(bot.symbol, 15) or 0.0
            except Exception:
                _mv = 0.0
            _min_dist = 0.20 * _mv
            result = StdDevStrategyService.run_backtest(
                df,
                symbol=bot.symbol,
                deviation_factor=pick_float('deviation_factor', float(params.get('deviation_factor', 1.4))),
                chunk_size=max(1, pick_int('chunk_size', int(params.get('chunk_size', 500)))),
                rolling=pick_bool('rolling', bool(params.get('rolling', True))),
                min_degree=pick_float('min_degree', float(params.get('min_degree', 45.0))),
                use_slope=pick_bool('use_slope', bool(params.get('use_slope', True))),
                slope_lookback=max(1, pick_int('slope_lookback', int(params.get('slope_lookback', 50)))),
                entry_vwap_window=max(1, pick_int('entry_vwap_window', int(params.get('entry_vwap_window', 21)))),
                exit_vwap_window=max(1, pick_int('exit_vwap_window', int(params.get('exit_vwap_window', 9)))),
                entry_confirm_bars=max(0, min(5, pick_int('entry_confirm_bars', int(params.get('entry_confirm_bars', 1))))),
                exit_confirm_bars=max(0, min(5, pick_int('exit_confirm_bars', int(params.get('exit_confirm_bars', 1))))),
                exit_body_multiplier=max(0.1, pick_float('exit_body_multiplier', float(params.get('exit_body_multiplier', 0.75)))),
                htf_vwap_timeframe=str(params.get('htf_vwap_timeframe', '1h')),
                vwap_state_entry=bool(params.get('vwap_state_entry', False)),
                use_adx=bool(params.get('use_adx', False)),
                adx_threshold=float(params.get('adx_threshold', 20.0)),
                adx_period=int(params.get('adx_period', 14)),
                entry_buffer_sigma=float(params.get('entry_buffer_sigma', 0.0)),
                band_cross_sigma=float(params.get('band_cross_sigma', 0.0)),
                min_distance=_min_dist,
                profit_lock_sigma=pick_float('profit_lock_sigma', float(params.get('profit_lock_sigma', 1.25))),
                profit_lock_gap_sigma=pick_float('profit_lock_gap_sigma', float(params.get('profit_lock_gap_sigma', 0.75))),
                profit_arm_sigma=pick_float('profit_arm_sigma', float(params.get('profit_arm_sigma', 1.2))),
                profit_giveback_sigma=pick_float('profit_giveback_sigma', float(params.get('profit_giveback_sigma', 0.25))),
                exit_trend_gate=max(0, min(5, pick_int('exit_trend_gate', int(params.get('exit_trend_gate', 1))))),
                stop_loss_sigma=pick_float('stop_loss_sigma', float(params.get('stop_loss_sigma', 1.0))),
                trail_sigma=pick_float('trail_sigma', float(params.get('trail_sigma', 1.0))),
                slope_decay_deg=pick_float('slope_decay_deg', float(params.get('slope_decay_deg', 20.0))),
                slope_exit_mid_confirm=pick_bool('slope_exit_mid_confirm', bool(params.get('slope_exit_mid_confirm', True))),
                qty=qty,
                fee_pct=fee_pct,
                chart_tail_n=chart_len,
            )
        elif strat == 'multi_timeframe':
            from trading.services.multi_timeframe_strategy_service import MultiTimeframeStrategyService as MTF
            mtf = dict(params)
            for _k in MTF.DEFAULT_PARAMS:
                if _k in overrides:
                    mtf[_k] = overrides[_k]
            result = MTF.run_backtest(df, symbol=bot.symbol, qty=qty, fee_pct=fee_pct, **mtf)
            try:
                _calc = MTF._prepare(df, mtf)
                _rr = _calc.iloc[-2] if len(_calc) >= 2 else _calc.iloc[-1]
                result['mtf_indicators'] = {
                    'mode': mtf.get('mtf_mode', 'auto'),
                    'adx': round(float(_rr['adx']), 2),
                    'rsi': round(float(_rr['rsi']), 2),
                    'ema_fast': round(float(_rr['ema_fast']), 4),
                    'ema_medium': round(float(_rr['ema_medium']), 4),
                    'ema_slow': round(float(_rr['ema_slow']), 4),
                    'htf_trend': 'up' if float(_rr['htf_fast']) > float(_rr['htf_slow']) else 'down',
                    'long_ok': bool(_rr['long_entry']),
                    'short_ok': bool(_rr['short_entry']),
                }
            except Exception:
                pass
            _ema_f = df['close'].ewm(span=int(mtf.get('ema_fast', 9)), adjust=False).mean()
            _ema_m = df['close'].ewm(span=int(mtf.get('ema_medium', 21)), adjust=False).mean()
            _ema_s = df['close'].ewm(span=int(mtf.get('ema_slow', 50)), adjust=False).mean()
            _markers = [
                {'id': t['id'], 'side': t['side'], 'entry_time': t['entry_time'],
                 'entry_price': t['entry_price'], 'exit_time': t.get('exit_time'),
                 'exit_price': t.get('exit_price')}
                for t in result['recent_trades']
            ]
            result['chart'] = {
                'symbol': bot.symbol, 'interval': interval, 'strategy': 'multi_timeframe',
                'timestamps': [ts.isoformat() for ts in df.index],
                'unix_times': [int(ts.timestamp()) for ts in df.index],
                'open': [float(v) for v in df['open']],
                'high': [float(v) for v in df['high']],
                'low': [float(v) for v in df['low']],
                'close': [float(v) for v in df['close']],
                'raw_open': [float(v) for v in df['open']],
                'raw_high': [float(v) for v in df['high']],
                'raw_low': [float(v) for v in df['low']],
                'raw_close': [float(v) for v in df['close']],
                'fast_ema': [float(v) for v in _ema_f],
                'slow_ema': [float(v) for v in _ema_m],
                'vslow_ema': [float(v) for v in _ema_s],
                'trade_markers': _markers,
                'pivots': [],
            }
        elif strat in ('vwap', 'vwap_both'):
            from trading.services.vwap_strategy_service import VwapStrategyService
            result = VwapStrategyService.run_backtest(
                df,
                symbol=bot.symbol,
                vwap_window=max(2, pick_int('vwap_window', int(params.get('vwap_window', 21)))),
                deviation_factor=pick_float('deviation_factor', float(params.get('deviation_factor', 0.3))),
                takeprofit_pct=pick_float('tp_pct', float(params.get('tp_pct', 1.0))) / 100.0,
                stoploss_pct=pick_float('sl_pct', float(params.get('sl_pct', 0.3))) / 100.0,
                qty=qty,
                fee_pct=fee_pct,
                allow_short=(strat == 'vwap_both'),
                chart_tail_n=chart_len,
            )
        else:
            result = StrategyService.run_backtest(
                df,
                symbol=bot.symbol,
                fast_period=max(1, pick_int('fast_ema_period', int(bot.fast_ema_period))),
                slow_period=max(1, pick_int('slow_ema_period', int(bot.slow_ema_period))),
                vslow_period=max(1, pick_int('vslow_ema_period', int(bot.vslow_ema_period))),
                qty=qty,
                fee_pct=fee_pct,
                chart_tail_n=chart_len,
            )

        result['chart']['interval'] = interval
        result['sim_meta'] = {
            'symbol': bot.symbol,
            'interval': interval,
            'strategy': strat,
            'qty': qty,
            'fee_pct': fee_pct * 100.0,
            'candles': chart_len,
            'last_price': last_close,
        }
        return JsonResponse({'ok': True, **result})
    except Exception as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)


@require_POST
def api_bot_simulate_ai_view(request, bot_id: int):
    """Run the simulation, build a full log, and ask the AI coach for improvements."""
    from django.test import RequestFactory
    from trading.services.ai_coach import (
        analyze_simulation,
        build_simulation_log,
        image_part,
        validate_suggestions,
    )

    bot = get_object_or_404(BotConfig.objects.select_related('account'), id=bot_id)
    try:
        body = json.loads(request.body.decode('utf-8')) if request.body else {}
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Invalid JSON payload.', 'log': ''}, status=400)
    if not isinstance(body, dict):
        body = {}
    overrides = body.get('params') if isinstance(body.get('params'), dict) else {}
    remove_params = body.get('remove_params')
    if not isinstance(remove_params, list):
        remove_params = []
    remove_params = [str(k) for k in remove_params if isinstance(k, str)]
    persist_changes = bool(body.get('persist', True))
    apply_to_portfolio = bool(body.get('apply_to_portfolio', False))
    user_note = str(body.get('user_note') or '').strip()[:2000]
    image_urls = [body.get('chart_image'), body.get('pnl_image'), body.get('user_image')]

    source = str(body.get('source') or 'backtest').lower()
    if source == 'trades':
        try:
            sim_data = _trades_replay_payload(bot, overrides, remove_params)
        except Exception as exc:
            return JsonResponse({'ok': False, 'error': str(exc), 'log': ''}, status=400)
    else:
        sim_body = json.dumps({'params': overrides, 'remove_params': remove_params})
        sim_req = RequestFactory().post('/', data=sim_body, content_type='application/json')
        sim_resp = api_bot_simulate_view.__wrapped__(sim_req, bot_id=bot.id)
        try:
            sim_data = json.loads(sim_resp.content)
        except ValueError:
            return JsonResponse({'ok': False, 'error': 'Simulation did not return JSON.', 'log': ''}, status=500)
    if not sim_data.get('ok'):
        return JsonResponse(
            {'ok': False, 'error': sim_data.get('error') or 'Simulation failed.', 'log': ''},
            status=400,
        )

    log = build_simulation_log(bot, sim_data, overrides, remove_params)
    parts = [image_part(url) for url in image_urls]
    try:
        report = analyze_simulation(bot, sim_data, log, parts, user_note=user_note)
    except Exception as exc:
        return JsonResponse({'ok': False, 'error': str(exc), 'log': log}, status=502)

    suggestions = report.get('suggested_changes') or {}
    additions = report.get('parameters_to_add') or {}
    removals = report.get('parameters_to_remove') or []
    validation = None
    meta = sim_data.get('sim_meta') or {}
    interval = meta.get('interval') or bot.interval
    qty = float(meta.get('qty') or 1.0)
    fee_pct = float(meta.get('fee_pct') or 0.0) / 100.0
    try:
        analysis_client = BinanceService(
            allow_env_credentials=False,
            demo=False,
            testnet=False,
            market='futures',
        )
        df = analysis_client.fetch_klines_history(symbol=bot.symbol, interval=interval, limit=10000)
        validated = validate_suggestions(
            bot, df, overrides, suggestions, additions, removals, qty, fee_pct,
        )
        tested = validated.get('tested', 0)
        improved = bool(validated.get('improved'))
        if tested == 0:
            suggestions = validated.get('changes') or suggestions
            additions = validated.get('additions') or additions
            removals = validated.get('removals') or removals
            validation = {'improved': False, 'tested': 0, 'after_summary': None}
        elif improved:
            suggestions = validated.get('changes') or {}
            additions = validated.get('additions') or {}
            removals = validated.get('removals') or []
            validation = {
                'improved': True,
                'tested': tested,
                'after_summary': validated.get('after_summary'),
            }
        else:
            suggestions = {}
            additions = {}
            removals = []
            validation = {
                'improved': False,
                'tested': tested,
                'after_summary': validated.get('after_summary'),
            }
    except Exception as exc:
        suggestions = {}
        additions = {}
        removals = []
        validation = {'improved': False, 'tested': 0, 'error': str(exc)}
    report['suggested_changes'] = suggestions
    report['parameters_to_add'] = additions
    report['parameters_to_remove'] = removals

    saved_bot = False
    portfolio_updated = 0
    if persist_changes and bool((validation or {}).get('improved')) and (suggestions or additions or removals):
        try:
            effective_params = dict(bot.strategy_params or {})
            for key, value in overrides.items():
                if key not in ("interval", "qty"):
                    effective_params[key] = value
            effective_params.update(suggestions or {})
            effective_params.update(additions or {})
            for key in list(remove_params) + list(removals or []):
                effective_params.pop(key, None)
            bot.strategy_params = effective_params
            bot.save(update_fields=['strategy_params', 'updated_at'])
            saved_bot = True
            if apply_to_portfolio and bot.account_id is not None:
                siblings = BotConfig.objects.filter(
                    account_id=bot.account_id,
                    strategy_type=bot.strategy_type,
                ).exclude(id=bot.id)
                for sib in siblings:
                    sib_params = dict(sib.strategy_params or {})
                    for key, value in overrides.items():
                        if key not in ("interval", "qty"):
                            sib_params[key] = value
                    sib_params.update(suggestions or {})
                    sib_params.update(additions or {})
                    for key in list(remove_params) + list(removals or []):
                        sib_params.pop(key, None)
                    sib.strategy_params = sib_params
                    sib.save(update_fields=['strategy_params', 'updated_at'])
                    portfolio_updated += 1
        except Exception:
            saved_bot = False
            portfolio_updated = 0

    try:
        effective_params = dict(bot.strategy_params or {})
        for key in remove_params:
            effective_params.pop(key, None)
        for key, value in overrides.items():
            if key not in ("interval", "qty"):
                effective_params[key] = value
        effective_params.update(suggestions or {})
        effective_params.update(additions or {})
        for key in list(remove_params) + list(removals or []):
            effective_params.pop(key, None)
        AIAnalysisLog.objects.create(
            bot_config=bot,
            symbol=bot.symbol,
            interval=interval,
            strategy_type=bot.strategy_type or "",
            params=effective_params,
            suggestions=suggestions,
            additions=additions,
            removals=removals,
            diagnosis=report.get('diagnosis') or "",
            mistakes=report.get('mistakes') or [],
            exit_analysis=report.get('exit_analysis') or "",
            expected_effect=report.get('expected_effect') or "",
            model=report.get('model') or "",
            before_summary=sim_data.get('summary') or {},
            after_summary=(validation or {}).get('after_summary') or sim_data.get('summary') or {},
            improved=bool((validation or {}).get('improved')),
            validated_tested=int((validation or {}).get('tested') or 0),
        )
    except Exception:
        pass

    return JsonResponse({
        'ok': True,
        'report': report,
        'suggestions': suggestions,
        'additions': additions,
        'removals': removals,
        'validation': validation,
        'saved': saved_bot,
        'portfolio_updated': portfolio_updated,
        'log': log,
        'before_summary': sim_data.get('summary') or {},
        'sim_meta': meta,
    })


def api_bot_simulate_ai_history_view(request, bot_id: int):
    """Return stored AI Coach analyses for one bot, newest first."""
    bot = get_object_or_404(BotConfig.objects.select_related('account'), id=bot_id)
    rows = AIAnalysisLog.objects.filter(bot_config=bot).order_by('-created_at')[:100]
    history = []
    for row in rows:
        history.append({
            'id': row.id,
            'created_at': timezone.localtime(row.created_at).isoformat(),
            'symbol': row.symbol,
            'interval': row.interval,
            'strategy_type': row.strategy_type,
            'params': row.params or {},
            'suggestions': row.suggestions or {},
            'additions': row.additions or {},
            'removals': row.removals or [],
            'diagnosis': row.diagnosis,
            'mistakes': row.mistakes or [],
            'exit_analysis': row.exit_analysis,
            'expected_effect': row.expected_effect,
            'model': row.model,
            'before_summary': row.before_summary or {},
            'after_summary': row.after_summary or {},
            'improved': row.improved,
            'validated_tested': row.validated_tested,
        })
    return JsonResponse({'ok': True, 'history': history})


@require_POST
def api_copy_strategy_view(request, strategy_slug: str):
    """Copy a public strategy into a brand-new portfolio owned by the signed-in user."""
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return JsonResponse({"ok": False, "error": "Authentication required."}, status=401)
    catalog_strategy = get_strategy(strategy_slug)
    if catalog_strategy is None:
        return JsonResponse({"ok": False, "error": "Strategy not found."}, status=404)
    try:
        payload = _parse_json_or_post(request)
    except json.JSONDecodeError:
        return JsonResponse({"ok": False, "error": "Invalid JSON payload."}, status=400)

    strategy = Strategy.objects.filter(slug=catalog_strategy.slug).first()
    if strategy is None:
        strategy = Strategy.objects.create(
            slug=catalog_strategy.slug,
            name=catalog_strategy.name,
            short_name=catalog_strategy.short_name,
            tagline=catalog_strategy.tagline,
            description=catalog_strategy.description,
            timeframe=catalog_strategy.timeframe,
            icon=catalog_strategy.icon,
            accent=catalog_strategy.accent,
            strategy_types=list(catalog_strategy.strategy_types),
            indicators=list(catalog_strategy.indicators),
            entry_long=list(catalog_strategy.entry_long),
            entry_short=list(catalog_strategy.entry_short),
            exits=list(catalog_strategy.exits),
            risk=list(catalog_strategy.risk),
            params=[{"name": n, "description": d} for n, d in catalog_strategy.params],
        )
    try:
        account, link = create_portfolio_from_strategy(
            user,
            strategy,
            name=payload.get("name") or None,
            environment=payload.get("environment") or "PAPER",
            market=payload.get("market") or "futures",
            leverage=payload.get("leverage") or 5,
            allocated_capital=payload.get("allocated_capital") or None,
        )
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({
        "ok": True,
        "account": {
            "id": account.id,
            "name": account.name,
            "slug": account.slug,
            "environment": account.environment,
            "market": account.market,
            "leverage": account.leverage,
            "url": reverse("trading:account_detail", args=[account.id]),
        },
        "strategy": {"id": strategy.id, "slug": strategy.slug, "name": strategy.name},
        "account_strategy_id": link.id,
        "account_trades": account.account_trades.count(),
        "bots": account.bots.count(),
    })


@require_POST
def trigger_cycle_view(request):
    """Manually trigger one trading cycle across active bots (optionally for one account)."""
    account_id = _resolve_account_id(request)
    if account_id is None and request.body:
        try:
            body = json.loads(request.body.decode("utf-8"))
            if body.get("account_id"):
                account_id = int(body["account_id"])
        except Exception:
            pass
    try:
        results = run_all_active_bots(account_id=account_id)
        has_error = any('error' in r for r in results)
        return JsonResponse({'ok': not has_error, 'results': results})
    except Exception as exc:
        return JsonResponse({'ok': False, 'error': str(exc), 'results': []}, status=500)


@require_POST
def create_account_view(request):
    """Create a new TradingAccount and optionally seed the 6 standard symbols."""
    try:
        payload = _parse_json_or_post(request)
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON payload.'}, status=400)

    name = str(payload.get('name', '')).strip()
    if not name:
        return JsonResponse({'ok': False, 'error': 'Account name is required.'}, status=400)
    if TradingAccount.objects.filter(name__iexact=name).exists():
        return JsonResponse({'ok': False, 'error': f'Account "{name}" already exists.'}, status=400)

    environment = str(payload.get('environment', 'DEMO')).strip().upper()
    market = str(payload.get('market', 'futures')).strip().lower()
    valid_envs = {k for k, _ in TradingAccount.ENVIRONMENT_CHOICES}
    valid_markets = {k for k, _ in TradingAccount.MARKET_CHOICES}
    if environment not in valid_envs:
        return JsonResponse({'ok': False, 'error': f'Invalid environment: {environment}.'}, status=400)
    if market not in valid_markets:
        return JsonResponse({'ok': False, 'error': f'Invalid market: {market}.'}, status=400)

    try:
        leverage = int(payload.get('leverage', 5))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'Leverage must be an integer.'}, status=400)
    if leverage < 1 or leverage > 125:
        return JsonResponse({'ok': False, 'error': 'Leverage must be between 1 and 125.'}, status=400)

    account = TradingAccount(
        name=name,
        environment=environment,
        market=market,
        leverage=leverage,
        portfolio_margin=_parse_bool(payload.get('portfolio_margin'), False),
        api_key=str(payload.get('api_key', '')).strip(),
        demo_api_key=str(payload.get('demo_api_key', '') or '').strip(),
        live_api_key=str(payload.get('live_api_key', '') or '').strip(),
        is_active=_parse_bool(payload.get('is_active'), True),
    )
    raw_secret = str(payload.get('api_secret', '') or '').strip()
    if raw_secret:
        account.set_api_secret(raw_secret)
    demo_secret = str(payload.get('demo_api_secret', '') or '').strip()
    if demo_secret:
        account.set_demo_api_secret(demo_secret)
    live_secret = str(payload.get('live_api_secret', '') or '').strip()
    if live_secret:
        account.set_live_api_secret(live_secret)
    account.save()

    created_bots = []
    if _parse_bool(payload.get('seed_symbols'), True):
        created_bots = account.ensure_default_bots()

    return JsonResponse({
        'ok': True,
        'account': {
            'id': account.id,
            'name': account.name,
            'environment': account.environment,
            'market': account.market,
            'leverage': account.leverage,
            'masked_api_key': account.masked_api_key,
            'is_active': account.is_active,
        },
        'created_symbols': [b.symbol for b in created_bots],
    })


@require_POST
def update_account_view(request, account_id: int):
    """Update TradingAccount settings and credentials (blank api_secret keeps existing)."""
    account = get_object_or_404(TradingAccount, id=account_id)
    try:
        payload = _parse_json_or_post(request)
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON payload.'}, status=400)

    name = str(payload.get('name', account.name)).strip()
    if not name:
        return JsonResponse({'ok': False, 'error': 'Account name cannot be empty.'}, status=400)
    if TradingAccount.objects.filter(name__iexact=name).exclude(id=account.id).exists():
        return JsonResponse({'ok': False, 'error': f'Account "{name}" already exists.'}, status=400)

    environment = str(payload.get('environment', account.environment)).strip().upper()
    market = str(payload.get('market', account.market)).strip().lower()
    if environment not in {k for k, _ in TradingAccount.ENVIRONMENT_CHOICES}:
        return JsonResponse({'ok': False, 'error': f'Invalid environment: {environment}.'}, status=400)
    if market not in {k for k, _ in TradingAccount.MARKET_CHOICES}:
        return JsonResponse({'ok': False, 'error': f'Invalid market: {market}.'}, status=400)

    try:
        leverage = int(payload.get('leverage', account.leverage))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'Leverage must be an integer.'}, status=400)
    if leverage < 1 or leverage > 125:
        return JsonResponse({'ok': False, 'error': 'Leverage must be between 1 and 125.'}, status=400)

    account.name = name
    account.environment = environment
    account.market = market
    account.leverage = leverage
    if 'portfolio_margin' in payload:
        account.portfolio_margin = _parse_bool(payload.get('portfolio_margin'), account.portfolio_margin)
    if 'api_key' in payload:
        account.api_key = str(payload.get('api_key') or '').strip()
    raw_secret = str(payload.get('api_secret') or '').strip()
    if raw_secret:
        account.set_api_secret(raw_secret)
    if 'demo_api_key' in payload:
        account.demo_api_key = str(payload.get('demo_api_key') or '').strip()
    demo_secret = str(payload.get('demo_api_secret') or '').strip()
    if demo_secret:
        account.set_demo_api_secret(demo_secret)
    if 'live_api_key' in payload:
        account.live_api_key = str(payload.get('live_api_key') or '').strip()
    live_secret = str(payload.get('live_api_secret') or '').strip()
    if live_secret:
        account.set_live_api_secret(live_secret)
    if 'is_active' in payload:
        account.is_active = _parse_bool(payload.get('is_active'), account.is_active)

    account.save()

    return JsonResponse({
        'ok': True,
        'account': {
            'id': account.id,
            'name': account.name,
            'environment': account.environment,
            'market': account.market,
            'leverage': account.leverage,
            'masked_api_key': account.masked_api_key,
            'masked_demo_api_key': account.masked_demo_api_key,
            'masked_live_api_key': account.masked_live_api_key,
            'has_demo_credentials': account.has_demo_credentials,
            'has_live_credentials': account.has_live_credentials,
            'is_active': account.is_active,
        },
    })


@require_POST
def test_account_view(request, account_id: int):
    """Test Binance API credentials for a TradingAccount and persist health status."""
    account = get_object_or_404(TradingAccount, id=account_id)
    ok, msg, usdt_bal = BinanceService.from_account(account).test_connection()
    account.last_health_status = "OK" if ok else "ERROR"
    account.last_health_message = msg
    account.last_checked_at = timezone.now()
    account.save(update_fields=['last_health_status', 'last_health_message', 'last_checked_at'])
    return JsonResponse({
        'ok': ok,
        'status': account.last_health_status,
        'message': msg,
        'usdt_balance': usdt_bal,
    })


@require_POST
def toggle_account_view(request, account_id: int):
    """Toggle a TradingAccount's master is_active switch."""
    account = get_object_or_404(TradingAccount, id=account_id)
    account.is_active = not account.is_active
    account.save(update_fields=['is_active', 'updated_at'])
    return JsonResponse({'ok': True, 'id': account.id, 'is_active': account.is_active})


@require_POST
def seed_account_symbols_view(request, account_id: int):
    """Ensure all 6 default symbol bots exist for the given account."""
    account = get_object_or_404(TradingAccount, id=account_id)
    created = account.ensure_default_bots()
    return JsonResponse({
        'ok': True,
        'account_id': account.id,
        'created_count': len(created),
        'created_symbols': [b.symbol for b in created],
    })


@require_POST
def toggle_account_bots_view(request, account_id: int):
    """Bulk start or pause all bots belonging to an account."""
    account = get_object_or_404(TradingAccount, id=account_id)
    try:
        payload = _parse_json_or_post(request)
    except json.JSONDecodeError:
        payload = {}
    action = str(payload.get('action', 'pause')).strip().lower()
    active_flag = action in ('start', 'activate', 'on', 'true')
    updated = account.bots.update(is_active=active_flag, updated_at=timezone.now())
    return JsonResponse({
        'ok': True,
        'account_id': account.id,
        'is_active': active_flag,
        'updated_count': updated,
    })


@require_POST
def sync_account_positions_view(request, account_id: int):
    """Reconcile DB OPEN trades with live Binance exchange positions for an account."""
    """Check Demo/Exchange positions against Paper/DB trades and close any orphan/excess positions."""
    from trading.services.execution_service import ExecutionService
    account = get_object_or_404(TradingAccount, id=account_id)
    res = ExecutionService.reconcile_account_positions(account)
    res = ExecutionService.sync_exchange_to_paper(account)
    status_code = 200 if res.get('ok') else 400
    return JsonResponse(res, status=status_code)


@require_POST
def api_account_ai_optimize_view(request, account_id: int):
    """Queue the AI Coach optimizer for every active bot in an account."""
    account = get_object_or_404(TradingAccount, id=account_id)
    bot_count = BotConfig.objects.filter(account=account, is_active=True).count()
    if bot_count == 0:
        return JsonResponse({'ok': False, 'error': 'No active bots to optimize for this account.'}, status=400)

    from trading.services.ai_optimizer import lock_held

    if lock_held(f"account:{account.id}"):
        return JsonResponse({
            'ok': True,
            'queued': False,
            'message': 'AI optimization is already running for this account.',
        })

    try:
        from trading.tasks import optimize_account_bots_task

        task = optimize_account_bots_task.delay(account.id)
    except Exception as exc:
        return JsonResponse({'ok': False, 'error': f'Could not queue AI optimization: {exc}'}, status=503)

    return JsonResponse({
        'ok': True,
        'queued': True,
        'task_id': task.id,
        'bots': bot_count,
        'message': f'AI Coach queued for {bot_count} bot(s). Settings update as each backtest is validated.',
    })


def api_account_watchlist_view(request, account_id: int):
    """List watchlist symbols with 24h quotes, or add a symbol with POST."""
    account = get_object_or_404(TradingAccount, id=account_id)
    market = (account.market or "futures").lower()

    if request.method == "POST":
        try:
            body = _parse_json_or_post(request)
        except json.JSONDecodeError:
            return JsonResponse({'ok': False, 'error': 'Invalid JSON payload.'}, status=400)
        symbol = _normalize_watch_symbol(body.get('symbol'))
        if not symbol:
            return JsonResponse({'ok': False, 'error': 'Enter a symbol to add.'}, status=400)
        quote = _watchlist_quote(symbol, market)
        if not quote.get('ok'):
            return JsonResponse(
                {'ok': False, 'error': f'Could not find {symbol} on Binance {market} market.'},
                status=400,
            )
        item, created = WatchlistItem.objects.get_or_create(account=account, symbol=symbol)
        return JsonResponse({
            'ok': True,
            'created': created,
            'item': {'id': item.id, 'symbol': item.symbol, **quote},
        })

    rows = []
    bots_by_symbol = {
        b.symbol.upper(): b.id
        for b in BotConfig.objects.filter(account=account)
    }
    for item in WatchlistItem.objects.filter(account=account).order_by('symbol'):
        rows.append({
            'id': item.id,
            'symbol': item.symbol,
            'has_bot': item.symbol.upper() in bots_by_symbol,
            'bot_id': bots_by_symbol.get(item.symbol.upper()),
            **_watchlist_quote(item.symbol, market),
        })
    return JsonResponse({'ok': True, 'items': rows})


@require_POST
def api_account_watchlist_add_bot_view(request, account_id: int, item_id: int):
    """Create a 5m bot for a watchlist symbol and auto-tune its parameters."""
    account = get_object_or_404(TradingAccount, id=account_id)
    item = get_object_or_404(WatchlistItem, id=item_id, account_id=account_id)
    symbol = item.symbol.upper()

    existing = BotConfig.objects.filter(account=account, symbol=symbol).first()
    if existing is not None:
        return JsonResponse({
            'ok': True,
            'existing': True,
            'bot_id': existing.id,
            'symbol': symbol,
            'message': f'{symbol} already has bot #{existing.id}.',
        })

    market = (account.market or "futures").lower()
    try:
        df = _public_client(market).fetch_klines_history(symbol=symbol, interval="5m", limit=2000)
    except Exception as exc:
        return JsonResponse(
            {'ok': False, 'error': f'Could not load {symbol} 5m candles: {exc}'},
            status=400,
        )
    if df is None or len(df) < 100:
        return JsonResponse({'ok': False, 'error': f'Not enough 5m candles for {symbol}.'}, status=400)

    last_price = float(df["close"].iloc[-1])
    source = (
        BotConfig.objects.filter(account=account, strategy_type="stddev").order_by("-updated_at").first()
        or BotConfig.objects.filter(account=account).order_by("-updated_at").first()
    )
    strategy = (source.strategy_type if source else "stddev") or "stddev"
    if source is None:
        strategy = "stddev"
    default_params = {
        "deviation_factor": 1.4, "chunk_size": 500, "rolling": True,
        "min_degree": 45.0, "use_slope": True, "slope_lookback": 50,
        "entry_vwap_window": 21, "exit_vwap_window": 9,
        "entry_confirm_bars": 1, "exit_confirm_bars": 1,
        "exit_body_multiplier": 0.75, "profit_lock_sigma": 1.25,
        "profit_lock_gap_sigma": 0.75, "profit_arm_sigma": 1.2,
        "profit_giveback_sigma": 0.25, "exit_trend_gate": 1,
        "stop_loss_sigma": 1.0, "trail_sigma": 1.0,
        "slope_decay_deg": 20.0, "slope_exit_mid_confirm": True,
    }
    params = dict(source.strategy_params or {}) if source else dict(default_params)
    if strategy != "stddev":
        params = dict(source.strategy_params or {}) if source else {}

    initial_capital = Decimal("10000.00")
    fee_pct = Decimal(str(source.fee_pct)) if source else Decimal("0.0005")
    order_amount = Decimal(str(source.order_amount_usdt)) if source else Decimal("15.00")
    order_qty = Decimal("1.000000") if last_price <= float(initial_capital) else None
    label = "StdDev" if strategy == "stddev" else strategy.upper()

    from django.db import transaction

    with transaction.atomic():
        bot = BotConfig.objects.create(
            account=account,
            name=f"{account.name} - {symbol} {label} Bot",
            symbol=symbol,
            interval="5m",
            lookback="3 days ago UTC",
            strategy_type=strategy,
            strategy_params=params,
            fast_ema_period=source.fast_ema_period if source else 20,
            slow_ema_period=source.slow_ema_period if source else 50,
            vslow_ema_period=source.vslow_ema_period if source else 50,
            initial_capital=initial_capital,
            current_cash=initial_capital,
            order_amount_usdt=order_amount,
            order_qty=order_qty,
            fee_pct=fee_pct,
            mode=(source.mode if source else "DEMO"),
            mirror_to_demo=(source.mirror_to_demo if source else True),
            execute_live=False,
            is_active=True,
        )

    tuning = {"improved": False, "tested": 0}
    try:
        from trading.services.ai_coach import validate_suggestions

        qty_for_test = float(order_qty) if order_qty else float(order_amount / Decimal(str(last_price or 1)))
        tuning = validate_suggestions(
            bot, df, {}, {}, {}, [], qty_for_test, float(fee_pct)
        )
        if tuning.get("improved"):
            effective = dict(bot.strategy_params or {})
            for key in tuning.get("removals") or []:
                effective.pop(key, None)
            effective.update(tuning.get("changes") or {})
            effective.update(tuning.get("additions") or {})
            bot.strategy_params = effective
            bot.save(update_fields=["strategy_params", "updated_at"])
    except Exception as exc:
        logger.warning("Auto-tune failed for new watchlist bot %s: %s", symbol, exc)

    return JsonResponse({
        'ok': True,
        'existing': False,
        'bot_id': bot.id,
        'symbol': symbol,
        'interval': bot.interval,
        'improved': bool(tuning.get("improved")),
        'tested': int(tuning.get("tested") or 0),
        'after_summary': tuning.get("after_summary"),
        'params': bot.strategy_params,
    })


@require_POST
def api_account_watchlist_delete_view(request, account_id: int, item_id: int):
    item = get_object_or_404(WatchlistItem, id=item_id, account_id=account_id)
    item.delete()
    return JsonResponse({'ok': True})


def api_market_klines_view(request):
    """Candles for the watchlist chart modal (public market data, no API keys)."""
    symbol = _normalize_watch_symbol(request.GET.get('symbol'))
    if not symbol:
        return JsonResponse({'ok': False, 'error': 'symbol is required.'}, status=400)
    interval = (request.GET.get('interval') or '5m').strip().lower()
    if interval not in {'1m', '3m', '5m', '15m', '30m', '1h', '4h', '1d'}:
        interval = '5m'
    try:
        limit = int(request.GET.get('limit') or 200)
    except ValueError:
        limit = 200
    limit = max(20, min(500, limit))
    market = (request.GET.get('market') or 'futures').lower()

    try:
        df = _public_client(market).fetch_klines_history(symbol=symbol, interval=interval, limit=limit)
        df = df.tail(limit)
        candles = [
            {
                'time': int(ts.timestamp()),
                'open': float(row['open']),
                'high': float(row['high']),
                'low': float(row['low']),
                'close': float(row['close']),
            }
            for ts, row in df.iterrows()
        ]
        return JsonResponse({'ok': True, 'symbol': symbol, 'interval': interval, 'candles': candles})
    except Exception as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)


@require_POST
def create_bot_view(request):
    """Create a new symbol BotConfig under an account."""
    try:
        payload = _parse_json_or_post(request)
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON payload.'}, status=400)

    account_id = payload.get('account_id')
    if not account_id:
        return JsonResponse({'ok': False, 'error': 'account_id is required.'}, status=400)
    account = get_object_or_404(TradingAccount, id=account_id)

    symbol = str(payload.get('symbol', '')).strip().upper()
    if not symbol or not symbol.isalnum():
        return JsonResponse({'ok': False, 'error': 'Symbol must be an alphanumeric pair like BTCUSDT.'}, status=400)
    if BotConfig.objects.filter(account=account, symbol=symbol).exists():
        return JsonResponse({'ok': False, 'error': f'{symbol} already exists on {account.name}.'}, status=400)

    interval = str(payload.get('interval', '15m')).strip()
    mode = str(payload.get('mode', 'PAPER')).strip().upper()
    if interval not in {k for k, _ in BotConfig.INTERVAL_CHOICES}:
        return JsonResponse({'ok': False, 'error': f'Invalid interval: {interval}.'}, status=400)
    if mode not in {k for k, _ in BotConfig.MODE_CHOICES}:
        return JsonResponse({'ok': False, 'error': f'Invalid mode: {mode}.'}, status=400)

    try:
        fast_ema = int(payload.get('fast_ema_period', 20))
        slow_ema = int(payload.get('slow_ema_period', 50))
        vslow_ema = int(payload.get('vslow_ema_period', 50))
        order_amount = Decimal(str(payload.get('order_amount_usdt', '50.00')))
        raw_qty = payload.get('order_qty')
        order_qty = Decimal(str(raw_qty)) if raw_qty is not None and str(raw_qty).strip() != '' else None
    except (ValueError, TypeError, InvalidOperation):
        return JsonResponse({'ok': False, 'error': 'EMA periods, order size, and qty must be valid numbers.'}, status=400)

    if fast_ema < 2 or slow_ema <= fast_ema:
        return JsonResponse({'ok': False, 'error': 'Fast EMA must be >= 2 and strictly less than Slow EMA.'}, status=400)
    if vslow_ema < 2:
        return JsonResponse({'ok': False, 'error': 'VSlow EMA must be >= 2.'}, status=400)
    if order_amount < Decimal('10.00'):
        return JsonResponse({'ok': False, 'error': 'Order size must be at least $10.00 USDT.'}, status=400)
    if order_qty is not None and order_qty <= Decimal('0'):
        return JsonResponse({'ok': False, 'error': 'Order qty must be greater than 0.'}, status=400)

    bot = BotConfig.objects.create(
        account=account,
        name=str(payload.get('name') or f"{account.name} - {symbol} EMA Bot").strip(),
        symbol=symbol,
        interval=interval,
        fast_ema_period=fast_ema,
        slow_ema_period=slow_ema,
        vslow_ema_period=vslow_ema,
        order_amount_usdt=order_amount,
        order_qty=order_qty,
        mode=mode,
        mirror_to_demo=_parse_bool(payload.get('mirror_to_demo'), account.environment in ('DEMO', 'TESTNET')),
        execute_live=_parse_bool(payload.get('execute_live'), mode == 'LIVE'),
        is_active=_parse_bool(payload.get('is_active'), True),
    )
    return JsonResponse({'ok': True, 'bot_id': bot.id, 'symbol': bot.symbol})


@require_POST
def update_bot_view(request, bot_id: int):
    """Update BotConfig trading parameters (including variable fixed order_amount_usdt)."""
    bot = get_object_or_404(BotConfig, id=bot_id)
    try:
        payload = _parse_json_or_post(request)
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON payload.'}, status=400)

    symbol = str(payload.get('symbol', bot.symbol)).strip().upper()
    interval = str(payload.get('interval', bot.interval)).strip()
    mode = str(payload.get('mode', bot.mode)).strip().upper()
    strategy_type = str(payload.get('strategy_type', bot.strategy_type)).strip().lower()

    valid_intervals = {k for k, _ in BotConfig.INTERVAL_CHOICES}
    valid_modes = {k for k, _ in BotConfig.MODE_CHOICES}
    valid_strategies = {k for k, _ in BotConfig.STRATEGY_CHOICES}

    if not symbol or not symbol.isalnum():
        return JsonResponse({'ok': False, 'error': 'Symbol must be an alphanumeric pair like BTCUSDT.'}, status=400)
    if bot.account_id and symbol != bot.symbol:
        if BotConfig.objects.filter(account_id=bot.account_id, symbol=symbol).exclude(id=bot.id).exists():
            return JsonResponse({'ok': False, 'error': f'{symbol} already exists on {bot.account.name}.'}, status=400)
    if interval not in valid_intervals:
        return JsonResponse({'ok': False, 'error': f'Invalid interval: {interval}.'}, status=400)
    if mode not in valid_modes:
        return JsonResponse({'ok': False, 'error': f'Invalid mode: {mode}.'}, status=400)
    if strategy_type not in valid_strategies:
        return JsonResponse({'ok': False, 'error': f'Invalid strategy: {strategy_type}.'}, status=400)

    try:
        fast_ema = int(payload.get('fast_ema_period', bot.fast_ema_period))
        slow_ema = int(payload.get('slow_ema_period', bot.slow_ema_period))
        vslow_ema = int(payload.get('vslow_ema_period', bot.vslow_ema_period))
        order_amount = Decimal(str(payload.get('order_amount_usdt', bot.order_amount_usdt)))
        raw_qty = payload.get('order_qty', bot.order_qty)
        if raw_qty is None or str(raw_qty).strip() == '':
            order_qty = None
        else:
            order_qty = Decimal(str(raw_qty))
    except (ValueError, TypeError, InvalidOperation):
        return JsonResponse({'ok': False, 'error': 'EMA periods, order size, and qty must be valid numbers.'}, status=400)

    if fast_ema < 2 or slow_ema <= fast_ema:
        return JsonResponse({'ok': False, 'error': 'Fast EMA must be >= 2 and strictly less than Slow EMA.'}, status=400)
    if vslow_ema < 2:
        return JsonResponse({'ok': False, 'error': 'VSlow EMA must be >= 2.'}, status=400)
    if order_amount < Decimal('10.00'):
        return JsonResponse({'ok': False, 'error': 'Order size must be at least $10.00 USDT.'}, status=400)
    if order_qty is not None and order_qty <= Decimal('0'):
        return JsonResponse({'ok': False, 'error': 'Order qty must be greater than 0.'}, status=400)

    bot.symbol = symbol
    bot.interval = interval
    bot.strategy_type = strategy_type
    raw_params = payload.get('strategy_params')
    if isinstance(raw_params, dict):
        merged_params = dict(bot.strategy_params or {})
        merged_params.update(raw_params)
        bot.strategy_params = merged_params
    bot.fast_ema_period = fast_ema
    bot.slow_ema_period = slow_ema
    bot.vslow_ema_period = vslow_ema
    bot.order_amount_usdt = order_amount
    bot.order_qty = order_qty
    bot.mode = mode
    bot.mirror_to_demo = _parse_bool(payload.get('mirror_to_demo'), bot.mirror_to_demo)
    bot.execute_live = _parse_bool(payload.get('execute_live'), bot.execute_live)
    bot.is_active = _parse_bool(payload.get('is_active'), bot.is_active)
    bot.save()

    return JsonResponse({
        'ok': True,
        'bot': {
            'id': bot.id,
            'symbol': bot.symbol,
            'interval': bot.interval,
            'strategy_type': bot.strategy_type,
            'strategy_params': bot.strategy_params,
            'fast_ema': bot.fast_ema_period,
            'slow_ema': bot.slow_ema_period,
            'vslow_ema': bot.vslow_ema_period,
            'order_amount_usdt': float(bot.order_amount_usdt),
            'order_qty': float(bot.order_qty) if bot.order_qty is not None else None,
            'mode': bot.mode,
            'mirror_to_demo': bot.mirror_to_demo,
            'execute_live': bot.execute_live,
            'is_active': bot.is_active,
        }
    })


@require_POST
def toggle_bot_view(request, bot_id: int):
    """Toggle a bot's is_active flag."""
    bot = get_object_or_404(BotConfig, id=bot_id)
    bot.is_active = not bot.is_active
    bot.save(update_fields=['is_active', 'updated_at'])
    return JsonResponse({'ok': True, 'id': bot.id, 'is_active': bot.is_active})
