import json
from decimal import Decimal, InvalidOperation
from functools import wraps
from django.contrib.auth import authenticate, login, logout
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from trading.models import DEFAULT_BOT_SYMBOLS, BotConfig, SignalLog, Trade, TradingAccount
from trading.presentation import stddev_band_ladder_html
from trading.services.binance_service import BinanceService
from trading.services.strategy_service import StrategyService
from trading.tasks import run_all_active_bots


def _signal_visual_html(sig):
    """Colored StdDev ladder for a SignalLog, or None for other strategies."""
    bot = getattr(sig, "bot_config", None)
    if bot is not None and getattr(bot, "strategy_type", "") == "stddev":
        html = stddev_band_ladder_html(sig.price, sig.fast_ema, sig.slow_ema, sig.message)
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


@never_cache
def login_view(request):
    """Super Admin sign-in page."""
    if request.user.is_authenticated and (request.user.is_staff or request.user.is_superuser):
        return redirect("trading:dashboard")

    error = None
    next_url = request.GET.get("next") or request.POST.get("next") or "/"
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        user = authenticate(request, username=username, password=password)
        if user is not None and (user.is_staff or user.is_superuser):
            login(request, user)
            return redirect(next_url)
        error = "Invalid Super Admin credentials."

    return render(request, "trading/login.html", {"error": error, "next": next_url})


def logout_view(request):
    logout(request)
    return redirect("trading:login")


@_superadmin_required(api=False)
def dashboard_view(request):
    """Main Super Admin web dashboard rendering accounts, bots, trades, and strategy metrics."""
    account_id = _resolve_account_id(request)
    accounts = list(TradingAccount.objects.all().order_by('id'))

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

    context = {
        'accounts': accounts,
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
        'mode_choices': BotConfig.MODE_CHOICES,
        'environment_choices': TradingAccount.ENVIRONMENT_CHOICES,
        'market_choices': TradingAccount.MARKET_CHOICES,
        'default_symbols': DEFAULT_BOT_SYMBOLS,
    }
    return render(request, 'trading/dashboard.html', context)


@_superadmin_required(api=False)
def strategy_detail_view(request, strategy_slug: str):
    """Dedicated Strategy Detail & Live WebSocket Analysis Lab (separate from account trades)."""
    slug = str(strategy_slug).strip().lower()
    if slug not in {'ema', 'vwap', 'vwap_both', 'stddev'}:
        slug = 'ema'

    selected_bot = None
    raw_bot_id = request.GET.get('bot_id')
    if raw_bot_id:
        try:
            selected_bot = BotConfig.objects.filter(id=int(raw_bot_id)).first()
        except (ValueError, TypeError):
            selected_bot = None

    symbol = str(request.GET.get('symbol') or (selected_bot.symbol if selected_bot else 'BTCUSDT')).strip().upper()
    interval = str(request.GET.get('interval') or (selected_bot.interval if selected_bot else '5m')).strip()
    if interval not in {k for k, _ in BotConfig.INTERVAL_CHOICES}:
        interval = '5m'

    params = (selected_bot.strategy_params if selected_bot and isinstance(selected_bot.strategy_params, dict) else {})
    context = {
        'strategy_slug': 'vwap' if slug == 'vwap_both' else slug,
        'initial_vwap_both': (slug == 'vwap_both') or (selected_bot and selected_bot.strategy_type == 'vwap_both'),
        'symbol': symbol,
        'interval': interval,
        'selected_bot': selected_bot,
        'params': params,
        'interval_choices': BotConfig.INTERVAL_CHOICES,
        'default_symbols': DEFAULT_BOT_SYMBOLS,
    }
    return render(request, 'trading/strategy_detail.html', context)


@_superadmin_required(api=False)
def accounts_view(request):
    """Dedicated Super Admin page listing all TradingAccounts plus all-account Trades & Signal Stream."""
    accounts = list(TradingAccount.objects.all().order_by('id'))
    account_rows = [
        {
            'account': acct,
            'bots_active': acct.bots.filter(is_active=True).count(),
            'bots_total': acct.bots.count(),
        }
        for acct in accounts
    ]
    trade_qs = Trade.objects.select_related('bot_config', 'bot_config__account').order_by('-entry_time')
    signal_qs = SignalLog.objects.select_related('bot_config', 'bot_config__account').order_by('-timestamp')
    context = {
        'accounts': accounts,
        'account_rows': account_rows,
        'trades': list(trade_qs[:500]),
        'signals': _decorate_signals(list(signal_qs[:500])),
        'total_trades_count': trade_qs.count(),
        'total_signals_count': signal_qs.count(),
        'environment_choices': TradingAccount.ENVIRONMENT_CHOICES,
        'market_choices': TradingAccount.MARKET_CHOICES,
        'default_symbols': DEFAULT_BOT_SYMBOLS,
    }
    return render(request, 'trading/accounts.html', context)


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


@_superadmin_required(api=False)
def account_detail_view(request, account_id: int):
    """Super Admin detail page showing a single TradingAccount, its bots, trades, and signals."""
    from trading.services.execution_service import ExecutionService
    account = get_object_or_404(TradingAccount, id=account_id)
    bots = list(BotConfig.objects.filter(account=account).select_related('account').order_by('id'))
    trade_qs = Trade.objects.filter(bot_config__account=account).select_related('bot_config', 'bot_config__account').order_by('-entry_time')
    signal_qs = SignalLog.objects.filter(bot_config__account=account).select_related('bot_config', 'bot_config__account').order_by('-timestamp')
    signals_list = list(signal_qs[:500])
    for s in signals_list:
        iv = s.bot_config.interval if s.bot_config else '5m'
        s.close_timestamp = s.timestamp + _interval_timedelta(iv)
        s.visual_html = _signal_visual_html(s)
    active_count = sum(1 for b in bots if b.is_active)
    context = {
        'account': account,
        'bots': bots,
        'trades': list(trade_qs[:500]),
        'signals': signals_list,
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
        'pm2_services': _get_pm2_services_status(),
        'code_version': ExecutionService._CODE_VERSION,
    }
    return render(request, 'trading/account_detail.html', context)


@_superadmin_required(api=False)
def bot_trades_chart_view(request, bot_id: int):
    """Chart of a bot's candles with only the trades actually executed (not a backtest)."""
    import bisect

    bot = get_object_or_404(BotConfig.objects.select_related('account'), id=bot_id)
    trades = list(Trade.objects.filter(bot_config=bot).order_by('entry_time'))

    closed = [t for t in trades if t.exit_time is not None]
    wins = sum(1 for t in closed if (t.pnl or 0) > 0)
    losses = len(closed) - wins
    net_pnl = sum(float(t.pnl) for t in closed if t.pnl is not None)

    equity = 0.0
    peak_equity = 0.0
    max_dd = 0.0
    gross_win = 0.0
    gross_loss = 0.0
    for t in sorted([t for t in closed if t.pnl is not None], key=lambda x: x.exit_time):
        pnl = float(t.pnl)
        equity += pnl
        peak_equity = max(peak_equity, equity)
        max_dd = max(max_dd, peak_equity - equity)
        if pnl > 0:
            gross_win += pnl
        elif pnl < 0:
            gross_loss += pnl

    def _fmt_ist(dt):
        return timezone.localtime(dt).strftime('%m-%d %H:%M') if dt else '-'

    trade_rows = []
    for t in sorted(trades, key=lambda x: x.entry_time, reverse=True):
        trade_rows.append({
            'id': t.id,
            'side': t.side,
            'status': t.status,
            'entry_time': _fmt_ist(t.entry_time),
            'entry_price': float(t.entry_price),
            'quantity': float(t.quantity),
            'exit_time': _fmt_ist(t.exit_time),
            'exit_price': float(t.exit_price) if t.exit_price is not None else None,
            'pnl': float(t.pnl) if t.pnl is not None else None,
            'pnl_pct': float(t.pnl_pct) if t.pnl_pct is not None else None,
            'is_win': bool(t.is_win),
            'notes': t.notes or '',
        })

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
        },
        'candles': [],
        'lines': [],
        'params_label': '',
        'markers': [],
        'trades': trade_rows,
        'generated_at': timezone.localtime().strftime('%m-%d %H:%M:%S'),
        'stats': {
            'total': len(trades),
            'closed': len(closed),
            'open': len(trades) - len(closed),
            'wins': wins,
            'losses': losses,
            'win_rate': round(wins / len(closed) * 100, 1) if closed else 0,
            'net_pnl': round(net_pnl, 2),
            'max_drawdown': round(max_dd, 2),
            'avg_win': round(gross_win / wins, 2) if wins else 0.0,
            'avg_loss': round(gross_loss / losses, 2) if losses else 0.0,
            'gross_win': round(gross_win, 2),
            'gross_loss': round(gross_loss, 2),
            'profit_factor': round(gross_win / abs(gross_loss), 2) if gross_loss else None,
        },
        'window': None,
        'error': None,
    }

    try:
        client = BinanceService.for_bot(bot)
        df = client.fetch_klines_history(symbol=bot.symbol, interval=bot.interval, limit=3000)
        if client.is_demo:
            payload['bot']['feed'] = 'Demo'
        elif client.testnet:
            payload['bot']['feed'] = 'Testnet'
    except Exception as exc:
        payload['error'] = str(exc)
        return render(request, 'trading/bot_trades_chart.html', {'bot': bot, 'payload': payload, 'trade_rows': trade_rows})

    times = [int(ts.timestamp()) for ts in df.index]
    payload['candles'] = [
        {'time': t, 'open': float(o), 'high': float(h), 'low': float(l), 'close': float(c)}
        for t, o, h, l, c in zip(times, df['open'], df['high'], df['low'], df['close'])
    ]

    def _series_points(series_vals):
        import math
        pts = []
        for t, v in zip(times, series_vals):
            if v is not None:
                fv = float(v)
                if math.isfinite(fv):
                    pts.append({'time': t, 'value': fv})
        return pts

    if len(df) >= 20:
        strat = (bot.strategy_type or 'ema').lower()
        params = bot.strategy_params or {}
        if strat == 'stddev':
            from trading.services.std_dev_strategy_service import StdDevStrategyService
            dev_f = float(params.get('deviation_factor', 1.4))
            chunk_sz = int(params.get('chunk_size', 500))
            rolling = bool(params.get('rolling', True))
            min_deg = float(params.get('min_degree', 35.0))
            use_slope = bool(params.get('use_slope', True))
            slope_lb = int(params.get('slope_lookback', 50))
            lock_s = float(params.get('profit_lock_sigma', 0.9))
            sl_s = float(params.get('stop_loss_sigma', 1.25))
            trail_s = float(params.get('trail_sigma', 1.0))
            df_ind = StdDevStrategyService.prepare_dataframe(
                df,
                deviation_factor=dev_f,
                chunk_size=chunk_sz,
                rolling=rolling,
                min_degree=min_deg,
                use_slope=use_slope,
                slope_lookback=slope_lb,
            )
            payload['params_label'] = (
                f"dev={dev_f}σ · chunk={chunk_sz} · {'rolling' if rolling else 'static'} · "
                f"deg≥{min_deg}° ({'slope on' if use_slope else 'slope off'} · {slope_lb} bars) · "
                f"lock={lock_s}σ · SL={sl_s}σ · trail={trail_s}σ"
            )
            line_specs = [
                ('Reg Middle', 'middle', '#38bdf8', 2, 0),
                ('VWAP (21)', 'vwap', '#facc15', 2, 0),
                ('+1σ', 'upper', '#f59e0b', 1, 0),
                ('-1σ', 'lower', '#ec4899', 1, 0),
                ('+2σ', 'uppertwo', '#10b981', 1, 3),
                ('-2σ', 'lowertwo', '#f43f5e', 1, 3),
                ('+3σ', 'upperthree', '#059669', 1, 2),
                ('-3σ', 'lowerthree', '#be123c', 1, 2),
            ]
        elif strat in ('vwap', 'vwap_both'):
            from trading.services.vwap_strategy_service import VwapStrategyService
            vwap_w = int(params.get('vwap_window', 21))
            dev_f = float(params.get('deviation_factor', 0.3))
            df_ind = VwapStrategyService.prepare_dataframe(df, vwap_window=vwap_w, deviation_factor=dev_f)
            payload['params_label'] = f"VWAP({vwap_w}) · dev={dev_f}σ · TP={params.get('tp_pct', 1.0)}% · SL={params.get('sl_pct', 0.3)}%"
            line_specs = [
                (f'VWAP ({vwap_w})', 'vwap', '#38bdf8', 2, 0),
                ('Reg Upper', 'upper', '#f59e0b', 1, 0),
                ('Reg Middle', 'middle', '#94a3b8', 1, 0),
                ('Reg Lower', 'lower', '#ec4899', 1, 0),
            ]
        else:
            from trading.services.strategy_service import StrategyService
            fast_p = bot.fast_ema_period
            slow_p = bot.slow_ema_period
            vslow_p = bot.vslow_ema_period
            df_ind = StrategyService.prepare_dataframe(df, fast_period=fast_p, slow_period=slow_p, vslow_period=vslow_p)
            payload['params_label'] = f"EMA {fast_p}/{slow_p}/{vslow_p}"
            line_specs = [
                (f'EMA {fast_p}', f'EMA_{fast_p}', '#38bdf8', 2, 0),
                (f'EMA {slow_p}', f'EMA_{slow_p}', '#f59e0b', 2, 0),
                (f'VSlow {vslow_p}', 'EMA_VSLOW', '#ec4899', 1, 0),
                ('+0.5σ', 'EMA_STD_05_UP', '#10b981', 1, 3),
                ('-0.5σ', 'EMA_STD_05_DN', '#f43f5e', 1, 3),
                ('+1.0σ', 'EMA_STD_10_UP', '#059669', 1, 2),
                ('-1.0σ', 'EMA_STD_10_DN', '#be123c', 1, 2),
            ]

        for title, col, color, width, style in line_specs:
            if col in df_ind.columns:
                payload['lines'].append({
                    'title': title,
                    'color': color,
                    'lineWidth': width,
                    'lineStyle': style,
                    'data': _series_points(df_ind[col]),
                })
    if times:
        spacing = (times[1] - times[0]) if len(times) > 1 else 300

        def _snap(dt):
            u = int(dt.timestamp())
            i = bisect.bisect_left(times, u)
            best = None
            for j in (i - 1, i):
                if 0 <= j < len(times) and (best is None or abs(times[j] - u) < abs(times[best] - u)):
                    best = j
            if best is None or abs(times[best] - u) > spacing * 1.5:
                return None
            return times[best]

        markers = []
        for t in trades:
            is_short = t.side == 'SHORT'
            entry_t = _snap(t.entry_time) if t.entry_time else None
            if entry_t is not None:
                markers.append({
                    'time': entry_t,
                    'position': 'aboveBar' if is_short else 'belowBar',
                    'color': '#f43f5e' if is_short else '#10b981',
                    'shape': 'arrowDown' if is_short else 'arrowUp',
                    'text': f"{'SELL' if is_short else 'BUY'} #{t.id}",
                    'trade_id': t.id,
                    'kind': 'entry',
                    'price': float(t.entry_price),
                })
            if t.exit_time is not None and t.exit_price is not None:
                exit_t = _snap(t.exit_time)
                if exit_t is not None:
                    pnl = float(t.pnl) if t.pnl is not None else None
                    pnl_txt = ''
                    if pnl is not None:
                        pnl_txt = f" {'+' if pnl >= 0 else '-'}${abs(pnl):,.2f}"
                    markers.append({
                        'time': exit_t,
                        'position': 'belowBar' if is_short else 'aboveBar',
                        'color': '#f59e0b',
                        'shape': 'arrowUp' if is_short else 'arrowDown',
                        'text': f"{'SELLCLOSE' if is_short else 'BUYCLOSE'} #{t.id}{pnl_txt}",
                        'trade_id': t.id,
                        'kind': 'exit',
                        'price': float(t.exit_price),
                    })
        markers.sort(key=lambda m: m['time'])
        payload['markers'] = markers
        payload['window'] = {'from': times[0], 'to': times[-1]}

    return render(request, 'trading/bot_trades_chart.html', {'bot': bot, 'payload': payload, 'trade_rows': trade_rows})


@_superadmin_required(api=False)
def binance_setup_view(request):
    """Step-by-step guide for creating a Binance Demo account, API keys, and activating Futures."""
    return render(request, 'trading/binance_setup.html')


@_superadmin_required(api=True)
def api_status_view(request):
    """JSON API returning accounts, live Binance prices, balances, chart series, and DB state."""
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
            }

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

            if strat == 'stddev' and len(raw_df) >= 20:
                from trading.services.std_dev_strategy_service import StdDevStrategyService
                df = StdDevStrategyService.prepare_dataframe(
                    raw_df,
                    deviation_factor=float(s_params.get('deviation_factor', 1.4)),
                    chunk_size=int(s_params.get('chunk_size', 500)),
                    rolling=bool(s_params.get('rolling', True)),
                    min_degree=float(s_params.get('min_degree', 35.0)),
                    use_slope=bool(s_params.get('use_slope', True)),
                    slope_lookback=int(s_params.get('slope_lookback', 50)),
                ).tail(120)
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
                        'slope': str(df['slope'].iloc[-1]) if len(df) > 0 else 'positive',
                        'degree': round(float(df['degree'].iloc[-1]), 1) if len(df) > 0 else 0.0,
                    },
                    'stddev_diff': [float(c - m) for c, m in zip(df['close'], df['middle'])],
                    'slope_series': [str(v) for v in df['slope']],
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
            'is_win': t.is_win,
            'notes': t.notes,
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
            'fast_ema': float(s.fast_ema),
            'slow_ema': float(s.slow_ema),
            'executed': s.executed,
            'message': s.message,
            'visual_html': _signal_visual_html(s),
        }
        for s in signal_qs[:500]
    ]

    # Deduplicate market error summary while preserving order
    unique_errors = list(dict.fromkeys(market_errors))

    exchange_positions = []
    if account_id is not None and account_id in client_cache and account_id not in failed_accounts:
        try:
            pos_list = client_cache[account_id].get_exchange_positions()
            if isinstance(pos_list, list):
                exchange_positions = pos_list
        except Exception:
            exchange_positions = []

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
        'total_trades': trade_qs.count(),
        'total_signals': signal_qs.count(),
        'recent_trades': recent_trades,
        'recent_signals': recent_signals,
        'chart': chart_data,
    })


@_superadmin_required(api=True)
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
        elif strategy == 'stddev':
            chunk_size = max(20, int(payload.get('chunk_size', 500)))
            dev_factor = float(payload.get('deviation_factor', 1.4))
            min_degree = float(payload.get('min_degree', 35.0))
            raw_use_slope = payload.get('use_slope', True)
            use_slope = raw_use_slope if isinstance(raw_use_slope, bool) else str(raw_use_slope).strip().lower() in ('1', 'true', 'yes')
            raw_rolling = payload.get('rolling', True)
            rolling = raw_rolling if isinstance(raw_rolling, bool) else str(raw_rolling).strip().lower() in ('1', 'true', 'yes', 'rolling')
            profit_lock_sigma = max(0.0, float(payload.get('profit_lock_sigma', 0.9)))
            profit_lock_gap_sigma = max(0.0, float(payload.get('profit_lock_gap_sigma', 0.05)))
            stop_loss_sigma = max(0.0, float(payload.get('stop_loss_sigma', 1.25)))
            trail_sigma = max(0.1, float(payload.get('trail_sigma', 1.0)))
            slope_lookback = max(10, min(500, int(payload.get('slope_lookback', 50))))
            result = StdDevStrategyService.run_backtest(
                raw_df,
                symbol=symbol,
                deviation_factor=dev_factor,
                chunk_size=chunk_size,
                rolling=rolling,
                min_degree=min_degree,
                use_slope=use_slope,
                slope_lookback=slope_lookback,
                profit_lock_sigma=profit_lock_sigma,
                profit_lock_gap_sigma=profit_lock_gap_sigma,
                stop_loss_sigma=stop_loss_sigma,
                trail_sigma=trail_sigma,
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


@_superadmin_required(api=True)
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


@_superadmin_required(api=True)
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


@_superadmin_required(api=True)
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


@_superadmin_required(api=True)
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


@_superadmin_required(api=True)
@require_POST
def toggle_account_view(request, account_id: int):
    """Toggle a TradingAccount's master is_active switch."""
    account = get_object_or_404(TradingAccount, id=account_id)
    account.is_active = not account.is_active
    account.save(update_fields=['is_active', 'updated_at'])
    return JsonResponse({'ok': True, 'id': account.id, 'is_active': account.is_active})


@_superadmin_required(api=True)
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


@_superadmin_required(api=True)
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


@_superadmin_required(api=True)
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


@_superadmin_required(api=True)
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
        bot.strategy_params = raw_params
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


@_superadmin_required(api=True)
@require_POST
def toggle_bot_view(request, bot_id: int):
    """Toggle a bot's is_active flag."""
    bot = get_object_or_404(BotConfig, id=bot_id)
    bot.is_active = not bot.is_active
    bot.save(update_fields=['is_active', 'updated_at'])
    return JsonResponse({'ok': True, 'id': bot.id, 'is_active': bot.is_active})
