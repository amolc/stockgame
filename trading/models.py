from decimal import Decimal
from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify
from trading.crypto import decrypt_secret, encrypt_secret

DEFAULT_BOT_SYMBOLS = (
    "BTCUSDT",
    "SOXLUSDT",
    "QQQUSDT",
    "ETHUSDT",
    "NVDAUSDT",
    "TSLAUSDT",
)


class Strategy(models.Model):
    """A public/algorithmic strategy that owns bots and feeds account portfolios.

    A strategy is the algorithm (StdDev, Renko, Multi-Timeframe, ...), not an
    exchange account. Accounts attach to strategies through AccountStrategy and
    receive replicated AccountTrade rows as bots execute trades.
    """

    slug = models.SlugField(max_length=100, unique=True)
    name = models.CharField(max_length=150)
    short_name = models.CharField(max_length=80, blank=True, default="")
    tagline = models.CharField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    timeframe = models.CharField(max_length=80, blank=True, default="")
    icon = models.CharField(max_length=80, blank=True, default="")
    accent = models.CharField(max_length=16, blank=True, default="#f97316")
    strategy_types = models.JSONField(
        default=list,
        blank=True,
        help_text="BotConfig.strategy_type values grouped by this strategy.",
    )
    indicators = models.JSONField(default=list, blank=True)
    entry_long = models.JSONField(default=list, blank=True)
    entry_short = models.JSONField(default=list, blank=True)
    exits = models.JSONField(default=list, blank=True)
    risk = models.JSONField(default=list, blank=True)
    params = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def for_type(cls, strategy_type):
        """Resolve the Strategy row for a legacy BotConfig.strategy_type value."""
        from trading.strategy_catalog import strategy_slug_for_type

        slug = strategy_slug_for_type(strategy_type)
        if not slug:
            return None
        return cls.objects.filter(slug=slug).first()

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['id']
        verbose_name = "Strategy"
        verbose_name_plural = "Strategies"


class TradingAccount(models.Model):
    """
    Represents an isolated Binance trading account (credentials, market, environment).
    Managed by Super Admin; each account owns its own set of BotConfig instances.
    """
    ENVIRONMENT_CHOICES = (
        ('PAPER', 'Paper Only (No Exchange Orders)'),
        ('DEMO', 'Binance Demo (demo.binance.com)'),
        ('TESTNET', 'Binance Testnet'),
        ('LIVE', 'Binance Live (Mainnet)'),
    )

    MARKET_CHOICES = (
        ('futures', 'USDⓈ-M Futures'),
        ('spot', 'Spot'),
    )

    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='trading_accounts',
    )
    api_key = models.CharField(max_length=255, blank=True, default="")
    api_secret_encrypted = models.TextField(blank=True, default="")
    demo_api_key = models.CharField(max_length=255, blank=True, default="")
    demo_api_secret_encrypted = models.TextField(blank=True, default="")
    live_api_key = models.CharField(max_length=255, blank=True, default="")
    live_api_secret_encrypted = models.TextField(blank=True, default="")

    environment = models.CharField(max_length=16, choices=ENVIRONMENT_CHOICES, default='DEMO')
    market = models.CharField(max_length=16, choices=MARKET_CHOICES, default='futures')
    is_strategy_source = models.BooleanField(
        default=True,
        help_text="True for public strategy source portfolios; copied user portfolios are False.",
    )
    leverage = models.PositiveIntegerField(default=5)
    portfolio_margin = models.BooleanField(
        default=False,
        help_text="Live USDⓈ-M Futures are under Portfolio Margin (/papi) instead of classic futures (/fapi).",
    )
    is_active = models.BooleanField(default=True, help_text="Master toggle for all bots in this account")

    last_health_status = models.CharField(max_length=32, blank=True, default="")
    last_health_message = models.TextField(blank=True, default="")
    last_checked_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or "account"
            candidate = base
            idx = 2
            while TradingAccount.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f"{base}-{idx}"
                idx += 1
            self.slug = candidate
        super().save(*args, **kwargs)

    def set_api_secret(self, raw_secret: str) -> None:
        self.api_secret_encrypted = encrypt_secret((raw_secret or "").strip())

    def get_api_secret(self) -> str:
        return decrypt_secret(self.api_secret_encrypted)

    def set_demo_api_secret(self, raw_secret: str) -> None:
        self.demo_api_secret_encrypted = encrypt_secret((raw_secret or "").strip())

    def get_demo_api_secret(self) -> str:
        return decrypt_secret(self.demo_api_secret_encrypted)

    def set_live_api_secret(self, raw_secret: str) -> None:
        self.live_api_secret_encrypted = encrypt_secret((raw_secret or "").strip())

    def get_live_api_secret(self) -> str:
        return decrypt_secret(self.live_api_secret_encrypted)

    def credentials_for(self, env: str) -> tuple[str, str]:
        """Return the (api_key, api_secret) pair for a DEMO/TESTNET vs LIVE environment.

        The legacy single credential pair is only used for the account's own
        environment, so demo keys can never accidentally be used for live orders.
        """
        env = (env or self.environment or "").upper()
        if env == "LIVE":
            if self.live_api_key and self.get_live_api_secret():
                return self.live_api_key, self.get_live_api_secret()
        else:
            if self.demo_api_key and self.get_demo_api_secret():
                return self.demo_api_key, self.get_demo_api_secret()
        if env == (self.environment or "").upper():
            return self.api_key, self.get_api_secret()
        return "", ""

    @property
    def has_demo_credentials(self) -> bool:
        if self.demo_api_key and self.get_demo_api_secret():
            return True
        if (self.environment or "").upper() in ("DEMO", "TESTNET", "PAPER"):
            return bool(self.api_key and self.get_api_secret())
        return False

    @property
    def has_live_credentials(self) -> bool:
        if self.live_api_key and self.get_live_api_secret():
            return True
        if (self.environment or "").upper() == "LIVE":
            return bool(self.api_key and self.get_api_secret())
        return False

    @property
    def has_credentials(self) -> bool:
        return self.has_demo_credentials or self.has_live_credentials

    @property
    def masked_api_key(self) -> str:
        key = self.live_api_key or self.demo_api_key or self.api_key
        if not key:
            return "Not configured"
        if len(key) <= 10:
            return key[:2] + "..." + key[-2:]
        return f"{key[:4]}...{key[-4:]}"

    @staticmethod
    def _mask_key(key: str) -> str:
        if not key:
            return "Not configured"
        if len(key) <= 10:
            return key[:2] + "..." + key[-2:]
        return f"{key[:4]}...{key[-4:]}"

    @property
    def masked_demo_api_key(self) -> str:
        return self._mask_key(self.demo_api_key or "")

    @property
    def masked_live_api_key(self) -> str:
        return self._mask_key(self.live_api_key or "")

    def ensure_default_bots(self, symbols=DEFAULT_BOT_SYMBOLS) -> list["BotConfig"]:
        """Create missing BotConfig rows for all standard symbols using BTCUSDT defaults."""
        created = []
        existing = {
            sym.upper()
            for sym in self.bots.values_list("symbol", flat=True)
        }
        mirror = self.environment in ("DEMO", "TESTNET")
        for raw_sym in symbols:
            sym = raw_sym.strip().upper()
            if sym in existing:
                continue
            bot = BotConfig.objects.create(
                account=self,
                name=f"{self.name} - {sym} EMA Bot",
                symbol=sym,
                interval="3m",
                lookback="3 days ago UTC",
                fast_ema_period=20,
                slow_ema_period=50,
                initial_capital=Decimal("10000.00"),
                current_cash=Decimal("10000.00"),
                order_amount_usdt=Decimal("50.00"),
                fee_pct=Decimal("0.0005"),
                mode="DEMO" if mirror else "PAPER",
                mirror_to_demo=mirror,
                is_active=True,
            )
            created.append(bot)
            existing.add(sym)
        return created

    def __str__(self):
        status = "Active" if self.is_active else "Paused"
        return f"{self.name} [{self.environment} / {self.market}] ({status})"

    class Meta:
        ordering = ['id']
        verbose_name = "Trading Account"
        verbose_name_plural = "Trading Accounts"


class BotConfig(models.Model):
    """
    Configuration and runtime state for an automated trading bot instance.
    Can be edited directly via Django Admin or the Super Admin dashboard.
    """
    MODE_CHOICES = (
        ('PAPER', 'Paper Trading (Database Only)'),
        ('DEMO', 'Demo Account (Binance Demo)'),
        ('LIVE', 'Live Execution (Binance API)'),
    )

    INTERVAL_CHOICES = (
        ('1m', '1 Minute'),
        ('3m', '3 Minutes'),
        ('5m', '5 Minutes'),
        ('15m', '15 Minutes'),
        ('1h', '1 Hour'),
        ('4h', '4 Hours'),
        ('1d', '1 Day'),
    )
    STRATEGY_CHOICES = (
        ('ema', 'EMA Pullback'),
        ('vwap', 'VWAP Spread (Long)'),
        ('vwap_both', 'VWAP Spread (L+S)'),
        ('stddev', 'Ai Standard Deviation Regression'),
        ('renko', 'Ai Renko + HTF VWAP'),
        ('multi_timeframe', 'Ai Multi-Timeframe Trend'),
    )

    account = models.ForeignKey(
        TradingAccount,
        on_delete=models.CASCADE,
        related_name='bots',
        null=True,
        blank=True,
    )
    strategy = models.ForeignKey(
        Strategy,
        on_delete=models.PROTECT,
        related_name='bots',
        null=True,
        blank=True,
    )
    name = models.CharField(max_length=100, default="BTCUSDT EMA Crossover Bot")
    symbol = models.CharField(max_length=20, default="BTCUSDT")
    interval = models.CharField(max_length=5, choices=INTERVAL_CHOICES, default="3m")
    lookback = models.CharField(max_length=50, default="3 days ago UTC")

    fast_ema_period = models.PositiveIntegerField(default=20, help_text="Fast EMA span (e.g. 20)")
    slow_ema_period = models.PositiveIntegerField(default=50, help_text="Slow EMA span (e.g. 50)")
    vslow_ema_period = models.PositiveIntegerField(default=50, help_text="Very Slow EMA trend span (e.g. 50)")
    strategy_type = models.CharField(max_length=16, choices=STRATEGY_CHOICES, default="ema")
    strategy_params = models.JSONField(default=dict, blank=True)

    initial_capital = models.DecimalField(max_digits=16, decimal_places=2, default=10000.00)
    current_cash = models.DecimalField(max_digits=16, decimal_places=2, default=10000.00)
    order_amount_usdt = models.DecimalField(
        max_digits=16,
        decimal_places=2,
        default=50.00,
        help_text="Fixed USDT order size per automated BUY (minimum $10)"
    )
    order_qty = models.DecimalField(
        max_digits=16,
        decimal_places=6,
        null=True,
        blank=True,
        default=None,
        help_text="Fixed base-asset quantity per order (overrides order_amount_usdt when set)"
    )
    fee_pct = models.DecimalField(max_digits=6, decimal_places=4, default=0.0005, help_text="Trading fee (0.0005 = 0.05%)")

    is_active = models.BooleanField(default=True, help_text="Toggle bot execution on or off")
    mode = models.CharField(max_length=10, choices=MODE_CHOICES, default='PAPER')
    mirror_to_demo = models.BooleanField(
        default=True,
        help_text="Mirror every signal to the Binance Demo/Testnet account (requires demo API keys)"
    )
    execute_live = models.BooleanField(
        default=False,
        help_text="Also place REAL orders on the Binance Live account (requires live API keys). Paper and demo still run."
    )

    last_run_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        assigned_strategy = False
        if self.strategy_id is None and self.strategy_type:
            strategy = Strategy.for_type(self.strategy_type)
            if strategy is not None:
                self.strategy = strategy
                assigned_strategy = True
        if assigned_strategy and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'strategy'})
        super().save(*args, **kwargs)

    def __str__(self):
        status = "Active" if self.is_active else "Paused"
        acct = f"{self.account.name} | " if self.account_id else ""
        return f"{acct}{self.name} [{self.symbol} {self.interval}] ({status})"

    class Meta:
        verbose_name = "Bot Configuration"
        verbose_name_plural = "Bot Configurations"
        constraints = [
            models.UniqueConstraint(
                fields=['account', 'symbol'],
                condition=Q(account__isnull=False),
                name='uniq_account_symbol',
            )
        ]


class AccountStrategy(models.Model):
    """Explicit attachment of a trading account to a strategy.

    An account may follow several strategies; each active attachment receives
    replicated AccountTrade rows whenever the strategy's bots trade.
    """

    account = models.ForeignKey(
        TradingAccount,
        on_delete=models.CASCADE,
        related_name='account_strategies',
    )
    strategy = models.ForeignKey(
        Strategy,
        on_delete=models.CASCADE,
        related_name='account_strategies',
    )
    is_active = models.BooleanField(default=True)
    allocated_capital = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("10000.00"))
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.account.name} -> {self.strategy.slug}"

    class Meta:
        ordering = ['id']
        constraints = [
            models.UniqueConstraint(
                fields=['account', 'strategy'],
                name='uniq_account_strategy',
            )
        ]
        verbose_name = "Account Strategy"
        verbose_name_plural = "Account Strategies"


class Trade(models.Model):
    """
    Represents an open or closed position executed by the bot.
    """
    STATUS_CHOICES = (
        ('OPEN', 'Open (Holding)'),
        ('CLOSED', 'Closed'),
    )

    SIDE_CHOICES = (
        ('LONG', 'Long'),
        ('SHORT', 'Short'),
    )

    bot_config = models.ForeignKey(BotConfig, on_delete=models.CASCADE, related_name='trades')
    strategy = models.ForeignKey(
        Strategy,
        on_delete=models.SET_NULL,
        related_name='trades',
        null=True,
        blank=True,
    )
    symbol = models.CharField(max_length=20)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='OPEN')
    side = models.CharField(max_length=5, choices=SIDE_CHOICES, default='LONG')

    entry_time = models.DateTimeField(default=timezone.now)
    entry_price = models.DecimalField(max_digits=16, decimal_places=4)
    quantity = models.DecimalField(max_digits=16, decimal_places=8)
    cost = models.DecimalField(max_digits=16, decimal_places=4)
    stop_price = models.DecimalField(
        max_digits=16,
        decimal_places=4,
        null=True,
        blank=True,
        help_text="Planned volatility-based stop price for this position.",
    )
    target_price = models.DecimalField(
        max_digits=16,
        decimal_places=4,
        null=True,
        blank=True,
        help_text="Profit target set at entry (fixed until it becomes a trailing target).",
    )
    best_price = models.DecimalField(
        max_digits=16,
        decimal_places=8,
        null=True,
        blank=True,
        help_text="Running best close since entry (max for LONG, min for SHORT) used for the trailing level.",
    )

    exit_time = models.DateTimeField(null=True, blank=True)
    exit_price = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    net_revenue = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    pnl = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    pnl_pct = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    is_win = models.BooleanField(null=True, blank=True)

    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    close_email_sent_at = models.DateTimeField(null=True, blank=True)
    entry_email_sent_at = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        assigned_strategy = False
        if self.strategy_id is None and self.bot_config_id:
            bot = self.bot_config
            strategy = bot.strategy or Strategy.for_type(bot.strategy_type)
            if strategy is not None:
                self.strategy = strategy
                assigned_strategy = True
        if assigned_strategy and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'strategy'})
        super().save(*args, **kwargs)

    def __str__(self):
        pnl_str = f" | PnL: ${self.pnl:.2f}" if self.pnl is not None else ""
        return f"{self.symbol} {self.side} {self.status} (Entry: ${self.entry_price:.2f}{pnl_str})"

    @property
    def duration_display(self) -> str:
        """Human-readable holding time, e.g. '3h 15m'. Uses now for open trades."""
        if not self.entry_time:
            return "—"
        end = self.exit_time or timezone.now()
        total = int((end - self.entry_time).total_seconds())
        if total < 0:
            total = 0
        days, rem = divmod(total, 86400)
        hours, rem = divmod(rem, 3600)
        mins, _ = divmod(rem, 60)
        parts = []
        if days:
            parts.append(f"{days}d")
        if hours:
            parts.append(f"{hours}h")
        if mins and not days:
            parts.append(f"{mins}m")
        return " ".join(parts) or "<1m"

    class Meta:
        ordering = ['-entry_time']
        verbose_name = "Trade"
        verbose_name_plural = "Trades"


class AccountTrade(models.Model):
    """A per-account replication of a strategy Trade.

    Created/updated automatically for every active AccountStrategy attached to
    the trade's strategy. Multiple accounts can hold copies of the same source
    trade; (account, source_trade) is unique.
    """

    STATUS_CHOICES = Trade.STATUS_CHOICES
    SIDE_CHOICES = Trade.SIDE_CHOICES

    account = models.ForeignKey(
        TradingAccount,
        on_delete=models.CASCADE,
        related_name='account_trades',
    )
    strategy = models.ForeignKey(
        Strategy,
        on_delete=models.CASCADE,
        related_name='account_trades',
    )
    source_trade = models.ForeignKey(
        Trade,
        on_delete=models.CASCADE,
        related_name='account_copies',
    )
    symbol = models.CharField(max_length=20)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='OPEN')
    side = models.CharField(max_length=5, choices=SIDE_CHOICES, default='LONG')
    entry_time = models.DateTimeField(default=timezone.now)
    entry_price = models.DecimalField(max_digits=16, decimal_places=4)
    quantity = models.DecimalField(max_digits=16, decimal_places=8)
    cost = models.DecimalField(max_digits=16, decimal_places=4)
    stop_price = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    target_price = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    best_price = models.DecimalField(max_digits=16, decimal_places=8, null=True, blank=True)
    exit_time = models.DateTimeField(null=True, blank=True)
    exit_price = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    net_revenue = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    pnl = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    pnl_pct = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    is_win = models.BooleanField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def bot_config_id(self):
        """Source bot id for UI links that expect Trade.bot_config_id."""
        source = self.source_trade
        return source.bot_config_id if source is not None else None

    @property
    def duration_display(self) -> str:
        if not self.entry_time:
            return "—"
        end = self.exit_time or timezone.now()
        total = int((end - self.entry_time).total_seconds())
        if total < 0:
            total = 0
        days, rem = divmod(total, 86400)
        hours, rem = divmod(rem, 3600)
        mins, _ = divmod(rem, 60)
        parts = []
        if days:
            parts.append(f"{days}d")
        if hours:
            parts.append(f"{hours}h")
        if mins and not days:
            parts.append(f"{mins}m")
        return " ".join(parts) or "<1m"

    def __str__(self):
        return f"{self.account.name} | {self.symbol} {self.side} {self.status} (src #{self.source_trade_id})"

    class Meta:
        ordering = ['-entry_time']
        constraints = [
            models.UniqueConstraint(
                fields=['account', 'source_trade'],
                name='uniq_account_source_trade',
            )
        ]
        indexes = [
            models.Index(fields=['account', 'status']),
            models.Index(fields=['strategy', 'status']),
        ]
        verbose_name = "Account Trade"
        verbose_name_plural = "Account Trades"


class SignalLog(models.Model):
    """
    Logs every technical indicator signal evaluated by the background task.
    """
    SIGNAL_CHOICES = (
        ('BUY', 'BUY (Golden Cross)'),
        ('SELL', 'SELL (Death Cross)'),
        ('HOLD', 'HOLD'),
        ('BUYCLOSE', 'BUYCLOSE (Close Long)'),
        ('SELLCLOSE', 'SELLCLOSE (Close Short)'),
        ('NONE', 'NONE (Hold)'),
    )

    bot_config = models.ForeignKey(BotConfig, on_delete=models.CASCADE, related_name='signals')
    strategy = models.ForeignKey(
        Strategy,
        on_delete=models.SET_NULL,
        related_name='signals',
        null=True,
        blank=True,
    )
    timestamp = models.DateTimeField()
    symbol = models.CharField(max_length=20)
    signal_type = models.CharField(max_length=10, choices=SIGNAL_CHOICES)
    price = models.DecimalField(max_digits=16, decimal_places=4)
    fast_ema = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    slow_ema = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    details = models.JSONField(default=dict, blank=True)
    executed = models.BooleanField(default=False)
    message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        assigned_strategy = False
        if self.strategy_id is None and self.bot_config_id:
            bot = self.bot_config
            strategy = bot.strategy or Strategy.for_type(bot.strategy_type)
            if strategy is not None:
                self.strategy = strategy
                assigned_strategy = True
        if assigned_strategy and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'strategy'})
        super().save(*args, **kwargs)

    def __str__(self):
        return f"[{self.timestamp.strftime('%Y-%m-%d %H:%M')}] {self.symbol} {self.signal_type} @ ${self.price:.2f}"

    class Meta:
        ordering = ['-timestamp']
        verbose_name = "Signal Log"
        verbose_name_plural = "Signal Logs"


class AIAnalysisLog(models.Model):
    """Stored AI Coach analysis for a bot simulation, including the metrics after it ran."""

    bot_config = models.ForeignKey(
        BotConfig, on_delete=models.CASCADE, related_name='ai_analyses'
    )
    strategy = models.ForeignKey(
        Strategy,
        on_delete=models.SET_NULL,
        related_name='ai_analyses',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    symbol = models.CharField(max_length=30, blank=True, default="")
    interval = models.CharField(max_length=8, blank=True, default="")
    strategy_type = models.CharField(max_length=20, blank=True, default="")
    params = models.JSONField(default=dict, blank=True)
    suggestions = models.JSONField(default=dict, blank=True)
    additions = models.JSONField(default=dict, blank=True)
    removals = models.JSONField(default=list, blank=True)
    diagnosis = models.TextField(blank=True, default="")
    mistakes = models.JSONField(default=list, blank=True)
    exit_analysis = models.TextField(blank=True, default="")
    expected_effect = models.TextField(blank=True, default="")
    model = models.CharField(max_length=80, blank=True, default="")
    before_summary = models.JSONField(default=dict, blank=True)
    after_summary = models.JSONField(default=dict, blank=True)
    improved = models.BooleanField(default=False)
    validated_tested = models.IntegerField(default=0)

    def save(self, *args, **kwargs):
        assigned_strategy = False
        if self.strategy_id is None and self.bot_config_id:
            bot = self.bot_config
            strategy = bot.strategy or Strategy.for_type(bot.strategy_type)
            if strategy is not None:
                self.strategy = strategy
                assigned_strategy = True
        if assigned_strategy and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'strategy'})
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.bot_config.symbol} AI analysis @ {self.created_at:%Y-%m-%d %H:%M}"

    class Meta:
        ordering = ['-created_at']
        verbose_name = "AI Analysis Log"
        verbose_name_plural = "AI Analysis Logs"


class StrategyLogicVersion(models.Model):
    """AI-generated strategy logic, versioned with holdout metrics for rollback."""

    strategy_type = models.CharField(max_length=20)
    version = models.PositiveIntegerField()
    code = models.TextField()
    active = models.BooleanField(default=False)
    model = models.CharField(max_length=80, blank=True, default="")
    reason = models.TextField(blank=True, default="")
    before_summary = models.JSONField(default=dict, blank=True)
    after_summary = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        unique_together = [("strategy_type", "version")]
        verbose_name = "Strategy Logic Version"
        verbose_name_plural = "Strategy Logic Versions"

    def __str__(self):
        return f"{self.strategy_type} v{self.version} ({'active' if self.active else 'retired'})"


class WatchlistItem(models.Model):
    """Symbols a user tracks below the bots on an account page."""

    account = models.ForeignKey(
        TradingAccount, on_delete=models.CASCADE, related_name='watchlist_items'
    )
    symbol = models.CharField(max_length=20)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['symbol']
        constraints = [
            models.UniqueConstraint(
                fields=['account', 'symbol'],
                condition=Q(account__isnull=False),
                name='uniq_account_watchlist_symbol',
            )
        ]
        verbose_name = "Watchlist Item"
        verbose_name_plural = "Watchlist Items"

    def __str__(self):
        return f"{self.account.name} · {self.symbol}"


class PortfolioSnapshot(models.Model):
    """A point-in-time performance snapshot of one account's portfolio."""

    account = models.ForeignKey(
        TradingAccount, on_delete=models.CASCADE, related_name='portfolio_snapshots'
    )
    strategy = models.ForeignKey(
        Strategy,
        on_delete=models.SET_NULL,
        related_name='portfolio_snapshots',
        null=True,
        blank=True,
    )
    as_of = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    trades = models.IntegerField(default=0)
    wins = models.IntegerField(default=0)
    losses = models.IntegerField(default=0)
    win_rate = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    net_pnl = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    profit_factor = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    max_drawdown = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    sharpe = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    sortino = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    calmar = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    avg_daily_pnl = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    days = models.IntegerField(default=0)
    meta = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"{self.account.name} @ {self.as_of:%Y-%m-%d} · Sharpe {self.sharpe} · Net {self.net_pnl}"

    class Meta:
        ordering = ['-as_of', '-id']
        verbose_name = "Portfolio Snapshot"
        verbose_name_plural = "Portfolio Snapshots"

class ContactInquiry(models.Model):
    """A public contact or institutional strategy-automation enquiry."""

    KIND_CHOICES = (
        ("contact", "General contact"),
        ("automation", "Strategy automation"),
    )

    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default="contact")
    name = models.CharField(max_length=150)
    email = models.EmailField(max_length=200)
    company = models.CharField(max_length=200, blank=True, default="")
    role = models.CharField(max_length=120, blank=True, default="")
    aum_range = models.CharField(max_length=80, blank=True, default="")
    message = models.TextField()
    source = models.CharField(max_length=120, blank=True, default="")
    is_handled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"[{self.get_kind_display()}] {self.name} <{self.email}>"

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Contact Inquiry"
        verbose_name_plural = "Contact Inquiries"


class WinningPositionAlert(models.Model):
    """One screenshot email per winning open trade, sent after the 1-hour mark."""

    trade = models.OneToOneField(
        Trade, on_delete=models.CASCADE, related_name="winning_alert"
    )
    sent_at = models.DateTimeField(auto_now_add=True)
    recipients = models.TextField(blank=True, default="")
    unrealized_pnl = models.DecimalField(
        max_digits=16, decimal_places=4, null=True, blank=True
    )

    class Meta:
        ordering = ["-sent_at"]
        verbose_name = "Winning Position Alert"
        verbose_name_plural = "Winning Position Alerts"

    def __str__(self):
        return f"Alert for trade #{self.trade_id} at {self.sent_at:%Y-%m-%d %H:%M}"
