"""Keep AccountTrade ledgers in sync with Strategy trades."""

from __future__ import annotations

from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from trading.models import AccountStrategy, AccountTrade, BotConfig, Strategy, Trade, TradingAccount

MIRROR_FIELDS = (
    "symbol",
    "status",
    "side",
    "entry_time",
    "entry_price",
    "quantity",
    "cost",
    "stop_price",
    "target_price",
    "best_price",
    "exit_time",
    "exit_price",
    "net_revenue",
    "pnl",
    "pnl_pct",
    "is_win",
    "notes",
)


def resolve_trade_strategy(trade: Trade) -> Strategy | None:
    if trade is None:
        return None
    if trade.strategy_id and trade.strategy is not None:
        return trade.strategy
    if trade.bot_config_id:
        bot = trade.bot_config
        if bot.strategy_id and bot.strategy is not None:
            return bot.strategy
        return Strategy.for_type(bot.strategy_type)
    return None


def _mirror_values(trade: Trade) -> dict:
    return {field: getattr(trade, field) for field in MIRROR_FIELDS}


def sync_trade_to_accounts(trade: Trade) -> int:
    """Replicate one source Trade to every active account following its strategy."""
    strategy = resolve_trade_strategy(trade)
    if strategy is None:
        return 0
    values = _mirror_values(trade)
    account_ids = list(
        AccountStrategy.objects.filter(strategy=strategy, is_active=True)
        .values_list("account_id", flat=True)
    )
    synced = 0
    for account_id in account_ids:
        AccountTrade.objects.update_or_create(
            account_id=account_id,
            source_trade_id=trade.id,
            defaults={**values, "strategy_id": strategy.id},
        )
        synced += 1
    return synced


def sync_strategy_to_account(account_strategy: AccountStrategy) -> int:
    """Backfill every existing trade for the attached strategy into one account."""
    if account_strategy is None or not account_strategy.is_active:
        return 0
    strategy = account_strategy.strategy
    trades = list(
        Trade.objects.filter(Q(strategy=strategy) | Q(bot_config__strategy=strategy))
        .distinct()
        .order_by("id")
    )
    if not trades:
        return 0
    trade_ids = [trade.id for trade in trades]
    existing = {
        copy.source_trade_id: copy
        for copy in AccountTrade.objects.filter(
            account_id=account_strategy.account_id,
            source_trade_id__in=trade_ids,
        )
    }
    now = timezone.now()
    to_create, to_update = [], []
    for trade in trades:
        values = _mirror_values(trade)
        copy = existing.get(trade.id)
        if copy is None:
            to_create.append(
                AccountTrade(
                    account_id=account_strategy.account_id,
                    strategy_id=strategy.id,
                    source_trade_id=trade.id,
                    created_at=now,
                    updated_at=now,
                    **values,
                )
            )
        else:
            for field, value in values.items():
                setattr(copy, field, value)
            copy.strategy_id = strategy.id
            copy.updated_at = now
            to_update.append(copy)
    if to_create:
        AccountTrade.objects.bulk_create(to_create, batch_size=500)
    if to_update:
        AccountTrade.objects.bulk_update(
            to_update,
            [*MIRROR_FIELDS, "strategy", "updated_at"],
            batch_size=500,
        )
    return len(trades)


def sync_strategy_to_all_accounts(strategy: Strategy) -> int:
    total = 0
    for link in AccountStrategy.objects.filter(strategy=strategy, is_active=True):
        total += sync_strategy_to_account(link)
    return total


def source_bots_for_strategy(strategy: Strategy):
    """Return the public source bots for a strategy (never cloned copies)."""
    qs = BotConfig.objects.filter(strategy=strategy, account__isnull=False)
    source = list(qs.filter(account__is_strategy_source=True).order_by("account_id", "id"))
    if source:
        return source
    return list(qs.order_by("account_id", "id"))


def clone_strategy_bots_to_account(account: TradingAccount, strategy: Strategy, total_capital: Decimal) -> list[BotConfig]:
    """Copy the strategy's bot instruments into a portfolio with auto-sized capital.

    Cloned bots are PAPER and paused so the source strategy remains the single
    execution engine; quantities and per-bot capital are filled automatically.
    """
    source_bots = source_bots_for_strategy(strategy)
    if not source_bots:
        return []
    total = Decimal(str(total_capital or 0))
    if total <= 0:
        total = Decimal("10000.00")
    count = len(source_bots)
    per_bot = (total / count).quantize(Decimal("0.01"))
    remainder = total - (per_bot * count)
    created = []
    for idx, src in enumerate(source_bots):
        capital = per_bot + (remainder if idx == count - 1 else Decimal("0"))
        label = (src.get_strategy_type_display() or src.strategy_type or "Strategy")[:40]
        bot = BotConfig.objects.create(
            account=account,
            strategy=strategy,
            name=f"{account.name} - {src.symbol} {label} Bot"[:100],
            symbol=src.symbol,
            interval=src.interval,
            lookback=src.lookback,
            fast_ema_period=src.fast_ema_period,
            slow_ema_period=src.slow_ema_period,
            vslow_ema_period=src.vslow_ema_period,
            strategy_type=src.strategy_type,
            strategy_params=dict(src.strategy_params or {}),
            initial_capital=capital,
            current_cash=capital,
            order_amount_usdt=src.order_amount_usdt,
            order_qty=src.order_qty,
            fee_pct=src.fee_pct,
            is_active=False,
            mode="PAPER",
            mirror_to_demo=False,
            execute_live=False,
        )
        created.append(bot)
    return created


@transaction.atomic
def create_portfolio_from_strategy(
    user,
    strategy: Strategy,
    *,
    name: str | None = None,
    environment: str = "PAPER",
    market: str = "futures",
    leverage: int = 5,
    allocated_capital: Decimal | None = None,
) -> tuple[TradingAccount, AccountStrategy]:
    """Copy a strategy into a brand-new portfolio owned by ``user``.

    Creates the TradingAccount (marked as a copy, not a public strategy source),
    attaches it through AccountStrategy, clones the strategy's bot instruments
    with auto-sized capital/quantities, and backfills its AccountTrade ledger.
    """
    source_bots = source_bots_for_strategy(strategy)
    if allocated_capital is None:
        total = sum((Decimal(bot.initial_capital or 0) for bot in source_bots), Decimal("0"))
        allocated_capital = total if total > 0 else Decimal("10000.00")
    base_name = (name or f"{getattr(user, 'username', 'user')} - {strategy.short_name or strategy.name}").strip()[:100]
    candidate = base_name or strategy.slug
    suffix = 2
    while TradingAccount.objects.filter(name=candidate).exists():
        tail = f" ({suffix})"
        candidate = f"{base_name[: 100 - len(tail)]}{tail}"
        suffix += 1

    env = (environment or "PAPER").upper()
    if env not in {key for key, _ in TradingAccount.ENVIRONMENT_CHOICES}:
        env = "PAPER"
    mkt = (market or "futures").lower()
    if mkt not in {key for key, _ in TradingAccount.MARKET_CHOICES}:
        mkt = "futures"
    try:
        lev = max(1, min(125, int(leverage or 5)))
    except (TypeError, ValueError):
        lev = 5

    account = TradingAccount.objects.create(
        user=user,
        name=candidate,
        environment=env,
        market=mkt,
        leverage=lev,
        is_active=True,
        is_strategy_source=False,
    )
    link = AccountStrategy.objects.create(
        account=account,
        strategy=strategy,
        is_active=True,
        allocated_capital=Decimal(str(allocated_capital)),
    )
    clone_strategy_bots_to_account(account, strategy, Decimal(str(allocated_capital)))
    return account, link
