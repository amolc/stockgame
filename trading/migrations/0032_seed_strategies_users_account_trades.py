from decimal import Decimal

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import migrations
from django.utils import timezone

DEFAULT_USERS = (
    ("nitin001", "password123"),
    ("amolch001", "password123"),
    ("amolch002", "password123"),
)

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


def seed_strategies_users_and_account_trades(apps, schema_editor):
    Strategy = apps.get_model("trading", "Strategy")
    TradingAccount = apps.get_model("trading", "TradingAccount")
    BotConfig = apps.get_model("trading", "BotConfig")
    Trade = apps.get_model("trading", "Trade")
    SignalLog = apps.get_model("trading", "SignalLog")
    AIAnalysisLog = apps.get_model("trading", "AIAnalysisLog")
    PortfolioSnapshot = apps.get_model("trading", "PortfolioSnapshot")
    AccountStrategy = apps.get_model("trading", "AccountStrategy")
    AccountTrade = apps.get_model("trading", "AccountTrade")

    from trading.strategy_catalog import STRATEGIES

    slug_by_type = {}
    for spec in STRATEGIES:
        Strategy.objects.update_or_create(
            slug=spec.slug,
            defaults={
                "name": spec.name,
                "short_name": spec.short_name,
                "tagline": spec.tagline,
                "description": spec.description,
                "timeframe": spec.timeframe,
                "icon": spec.icon,
                "accent": spec.accent,
                "strategy_types": list(spec.strategy_types),
                "indicators": list(spec.indicators),
                "entry_long": list(spec.entry_long),
                "entry_short": list(spec.entry_short),
                "exits": list(spec.exits),
                "risk": list(spec.risk),
                "params": [
                    {"name": name, "description": desc}
                    for name, desc in spec.params
                ],
                "is_active": True,
            },
        )
        for strategy_type in spec.strategy_types:
            slug_by_type[strategy_type] = spec.slug

    strategies = {strategy.slug: strategy for strategy in Strategy.objects.all()}

    # 1. Attach bots and all trade/audit rows to their Strategy.
    for strategy_type, slug in slug_by_type.items():
        strategy = strategies.get(slug)
        if strategy is None:
            continue
        BotConfig.objects.filter(strategy_type=strategy_type).update(strategy_id=strategy.id)
        Trade.objects.filter(
            bot_config__strategy_type=strategy_type,
            strategy_id__isnull=True,
        ).update(strategy_id=strategy.id)
        SignalLog.objects.filter(
            bot_config__strategy_type=strategy_type,
            strategy_id__isnull=True,
        ).update(strategy_id=strategy.id)
        AIAnalysisLog.objects.filter(
            bot_config__strategy_type=strategy_type,
            strategy_id__isnull=True,
        ).update(strategy_id=strategy.id)

    # 2. Create default users (password = password123).
    app_label, model_name = settings.AUTH_USER_MODEL.split(".")
    User = apps.get_model(app_label, model_name)
    users = []
    for username, password in DEFAULT_USERS:
        user, created = User.objects.get_or_create(
            username=username,
            defaults={
                "password": make_password(password),
                "is_active": True,
                "is_staff": False,
                "is_superuser": False,
            },
        )
        if created:
            pass
        else:
            user.password = make_password(password)
            user.is_active = True
            user.save(update_fields=["password", "is_active"])
        users.append(user)

    # 3. One existing portfolio per user, and AccountStrategy attachments.
    accounts = list(TradingAccount.objects.order_by("id"))
    for idx, account in enumerate(accounts):
        if account.user_id is None and idx < len(users):
            account.user_id = users[idx].id
            account.save(update_fields=["user"])

    for account in accounts:
        bots = list(BotConfig.objects.filter(account_id=account.id))
        capital_by_slug = {}
        for bot in bots:
            slug = slug_by_type.get(bot.strategy_type)
            if not slug:
                continue
            capital_by_slug[slug] = capital_by_slug.get(slug, Decimal("0")) + Decimal(
                bot.initial_capital or 0
            )
        for slug, capital in capital_by_slug.items():
            strategy = strategies.get(slug)
            if strategy is None:
                continue
            AccountStrategy.objects.get_or_create(
                account_id=account.id,
                strategy_id=strategy.id,
                defaults={
                    "is_active": True,
                    "allocated_capital": capital or Decimal("10000.00"),
                },
            )

    # 4. Attach account-level snapshots to the account's strategy when unambiguous.
    for snapshot in PortfolioSnapshot.objects.filter(strategy_id__isnull=True):
        link = AccountStrategy.objects.filter(account_id=snapshot.account_id).order_by("id").first()
        if link is not None:
            snapshot.strategy_id = link.strategy_id
            snapshot.save(update_fields=["strategy"])

    # 5. Backfill AccountTrade copies for every attached account.
    now = timezone.now()
    for link in AccountStrategy.objects.filter(is_active=True).select_related("strategy"):
        strategy = link.strategy
        trades = Trade.objects.filter(strategy_id=strategy.id).order_by("id")
        existing_ids = set(
            AccountTrade.objects.filter(account_id=link.account_id).values_list(
                "source_trade_id", flat=True
            )
        )
        rows = []
        for trade in trades.iterator():
            if trade.id in existing_ids:
                continue
            rows.append(
                AccountTrade(
                    account_id=link.account_id,
                    strategy_id=strategy.id,
                    source_trade_id=trade.id,
                    **{field: getattr(trade, field) for field in MIRROR_FIELDS},
                    created_at=now,
                    updated_at=now,
                )
            )
        if rows:
            AccountTrade.objects.bulk_create(rows, batch_size=500)


def rollback_seed(apps, schema_editor):
    Strategy = apps.get_model("trading", "Strategy")
    TradingAccount = apps.get_model("trading", "TradingAccount")
    AccountStrategy = apps.get_model("trading", "AccountStrategy")
    AccountTrade = apps.get_model("trading", "AccountTrade")
    app_label, model_name = settings.AUTH_USER_MODEL.split(".")
    User = apps.get_model(app_label, model_name)

    AccountTrade.objects.all().delete()
    AccountStrategy.objects.all().delete()
    TradingAccount.objects.filter(user__username__in=[u for u, _ in DEFAULT_USERS]).update(user=None)
    User.objects.filter(username__in=[u for u, _ in DEFAULT_USERS]).delete()
    Strategy.objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("trading", "0031_strategy_tradingaccount_user_aianalysislog_strategy_and_more"),
    ]

    operations = [
        migrations.RunPython(seed_strategies_users_and_account_trades, rollback_seed),
    ]
