# Database ERD (trading app)

> Current schema after migration `0032_seed_strategies_users_account_trades`.
> Source of truth: `trading/models.py`.
> Last updated: 2026-12-27
>
> Django framework tables (`auth_*`, `django_*`) are omitted except the
> `TradingAccount.user_id` relationship to `auth_user`.

## 1. Entity relationship diagram

```mermaid
erDiagram
    AUTH_USER ||--o{ TRADING_ACCOUNT : "owns (SET_NULL)"
    TRADING_ACCOUNT ||--o{ ACCOUNT_STRATEGY : "follows (CASCADE)"
    STRATEGY ||--o{ ACCOUNT_STRATEGY : "followed by (CASCADE)"
    TRADING_ACCOUNT ||--o{ ACCOUNT_TRADE : "ledger (CASCADE)"
    STRATEGY ||--o{ ACCOUNT_TRADE : "generated from (CASCADE)"
    TRADE ||--o{ ACCOUNT_TRADE : "source trade (CASCADE)"
    STRATEGY ||--o{ BOT_CONFIG : "owns (PROTECT)"
    TRADING_ACCOUNT ||--o{ BOT_CONFIG : "runs (CASCADE, nullable)"
    BOT_CONFIG ||--o{ TRADE : "executes (CASCADE)"
    STRATEGY ||--o{ TRADE : "tags (SET_NULL)"
    BOT_CONFIG ||--o{ SIGNAL_LOG : "evaluates (CASCADE)"
    STRATEGY ||--o{ SIGNAL_LOG : "tags (SET_NULL)"
    BOT_CONFIG ||--o{ AI_ANALYSIS_LOG : "coached by (CASCADE)"
    STRATEGY ||--o{ AI_ANALYSIS_LOG : "tags (SET_NULL)"
    TRADING_ACCOUNT ||--o{ WATCHLIST_ITEM : "tracks (CASCADE)"
    TRADING_ACCOUNT ||--o{ PORTFOLIO_SNAPSHOT : "snapshots (CASCADE)"
    STRATEGY ||--o{ PORTFOLIO_SNAPSHOT : "tags (SET_NULL)"

    STRATEGY {
        bigint id PK
        varchar slug UK "unique public slug: stddev, renko, multitime..."
        varchar name
        varchar short_name
        varchar tagline
        text description
        varchar timeframe
        varchar icon
        varchar accent
        json strategy_types "legacy BotConfig.strategy_type values"
        json indicators
        json entry_long
        json entry_short
        json exits
        json risk
        json params
        boolean is_active
        datetime created_at
        datetime updated_at
    }

    TRADING_ACCOUNT {
        bigint id PK
        bigint user_id FK "nullable -> auth_user.id"
        varchar name UK "unique, max 100"
        varchar slug UK "unique, auto-generated"
        varchar api_key
        text api_secret_encrypted
        varchar demo_api_key
        text demo_api_secret_encrypted
        varchar live_api_key
        text live_api_secret_encrypted
        varchar environment "PAPER | DEMO | TESTNET | LIVE"
        varchar market "futures | spot"
        boolean is_strategy_source "true = public strategy source; copied portfolios false"
        integer leverage "default 5"
        boolean portfolio_margin
        boolean is_active
        varchar last_health_status
        text last_health_message
        datetime last_checked_at "nullable"
        datetime created_at
        datetime updated_at
    }

    ACCOUNT_STRATEGY {
        bigint id PK
        bigint account_id FK "-> TRADING_ACCOUNT.id"
        bigint strategy_id FK "-> STRATEGY.id"
        boolean is_active "replicate trades while true"
        decimal allocated_capital "16,2"
        datetime created_at
        datetime updated_at
    }

    ACCOUNT_TRADE {
        bigint id PK
        bigint account_id FK "-> TRADING_ACCOUNT.id"
        bigint strategy_id FK "-> STRATEGY.id"
        bigint source_trade_id FK "-> TRADE.id, unique per account"
        varchar symbol
        varchar status "OPEN | CLOSED"
        varchar side "LONG | SHORT"
        datetime entry_time
        decimal entry_price "16,4"
        decimal quantity "16,8"
        decimal cost "16,4"
        decimal stop_price "nullable"
        decimal target_price "nullable"
        decimal best_price "nullable"
        datetime exit_time "nullable"
        decimal exit_price "nullable"
        decimal net_revenue "nullable"
        decimal pnl "nullable"
        decimal pnl_pct "nullable"
        boolean is_win "nullable"
        text notes
        datetime created_at
        datetime updated_at
    }

    BOT_CONFIG {
        bigint id PK
        bigint account_id FK "nullable -> TRADING_ACCOUNT.id"
        bigint strategy_id FK "nullable -> STRATEGY.id"
        varchar name
        varchar symbol
        varchar interval
        varchar lookback
        integer fast_ema_period
        integer slow_ema_period
        integer vslow_ema_period
        varchar strategy_type "ema | vwap | vwap_both | stddev | renko | multi_timeframe"
        json strategy_params
        decimal initial_capital
        decimal current_cash
        decimal order_amount_usdt
        decimal order_qty "nullable"
        decimal fee_pct
        boolean is_active
        varchar mode "PAPER | DEMO | LIVE"
        boolean mirror_to_demo
        boolean execute_live
        datetime last_run_at "nullable"
        datetime created_at
        datetime updated_at
    }

    TRADE {
        bigint id PK
        bigint bot_config_id FK "-> BOT_CONFIG.id"
        bigint strategy_id FK "nullable -> STRATEGY.id"
        varchar symbol
        varchar status "OPEN | CLOSED"
        varchar side "LONG | SHORT"
        datetime entry_time
        decimal entry_price "16,4"
        decimal quantity "16,8"
        decimal cost "16,4"
        decimal stop_price "nullable"
        decimal target_price "nullable"
        decimal best_price "nullable"
        datetime exit_time "nullable"
        decimal exit_price "nullable"
        decimal net_revenue "nullable"
        decimal pnl "nullable"
        decimal pnl_pct "nullable"
        boolean is_win "nullable"
        text notes
        datetime created_at
    }

    SIGNAL_LOG {
        bigint id PK
        bigint bot_config_id FK "-> BOT_CONFIG.id"
        bigint strategy_id FK "nullable -> STRATEGY.id"
        datetime timestamp
        varchar symbol
        varchar signal_type "BUY | SELL | HOLD | BUYCLOSE | SELLCLOSE | NONE"
        decimal price "16,4"
        decimal fast_ema "nullable"
        decimal slow_ema "nullable"
        json details
        boolean executed
        text message
        datetime created_at
    }

    AI_ANALYSIS_LOG {
        bigint id PK
        bigint bot_config_id FK "-> BOT_CONFIG.id"
        bigint strategy_id FK "nullable -> STRATEGY.id"
        datetime created_at
        varchar symbol
        varchar interval
        varchar strategy_type
        json params
        json suggestions
        json additions
        json removals
        text diagnosis
        json mistakes
        text exit_analysis
        text expected_effect
        varchar model
        json before_summary
        json after_summary
        boolean improved
        integer validated_tested
    }

    WATCHLIST_ITEM {
        bigint id PK
        bigint account_id FK "-> TRADING_ACCOUNT.id"
        varchar symbol
        datetime created_at
    }

    PORTFOLIO_SNAPSHOT {
        bigint id PK
        bigint account_id FK "-> TRADING_ACCOUNT.id"
        bigint strategy_id FK "nullable -> STRATEGY.id"
        datetime as_of
        datetime created_at
        integer trades
        integer wins
        integer losses
        decimal win_rate
        decimal net_pnl
        decimal profit_factor
        decimal max_drawdown
        decimal sharpe
        decimal sortino
        decimal calmar
        decimal avg_daily_pnl
        integer days
        json meta
    }
```

## 2. Constraints and ownership

| Model | DB table | Key relationships / constraints |
|---|---|---|
| `Strategy` | `trading_strategy` | `slug` unique. Owns bots and tags trades/signals/AI logs/snapshots. `strategy_types` JSON maps legacy `BotConfig.strategy_type` values (e.g. `multi_timeframe` -> `multitime`). |
| `TradingAccount` | `trading_tradingaccount` | Optional `user` FK (`SET_NULL`, related name `trading_accounts`). `name` and `slug` unique. Owns bots, watchlist items, snapshots, account-strategy links and account trades. |
| `AccountStrategy` | `trading_accountstrategy` | Explicit account ↔ strategy attachment. Unique `(account, strategy)` `uniq_account_strategy`. Carries `is_active` and `allocated_capital`. |
| `AccountTrade` | `trading_accounttrade` | Per-account trade replication ledger. FKs to `account`, `strategy`, `source_trade`. Unique `(account, source_trade)` `uniq_account_source_trade`. Indexes on `(account, status)` and `(strategy, status)`. |
| `BotConfig` | `trading_botconfig` | Optional FKs to `TradingAccount` and `Strategy`. Partial unique `uniq_account_symbol` on `(account_id, symbol)` where account not null. `strategy` auto-filled from `strategy_type` when omitted. |
| `Trade` | `trading_trade` | FK to `BotConfig` (`CASCADE`), optional FK to `Strategy` (`SET_NULL`, auto-filled from bot). Source trades replicated into `AccountTrade`. |
| `SignalLog` | `trading_signallog` | FK to `BotConfig` (`CASCADE`), optional FK to `Strategy` (`SET_NULL`). |
| `AIAnalysisLog` | `trading_aianalysislog` | FK to `BotConfig` (`CASCADE`), optional FK to `Strategy` (`SET_NULL`). |
| `WatchlistItem` | `trading_watchlistitem` | FK to `TradingAccount` (`CASCADE`). Partial unique `uniq_account_watchlist_symbol` on `(account_id, symbol)`. |
| `PortfolioSnapshot` | `trading_portfoliosnapshot` | FK to `TradingAccount` (`CASCADE`), optional FK to `Strategy` (`SET_NULL`). |

## 3. How strategy replication works

```mermaid
flowchart LR
    S["Strategy"] --> B["BotConfig bots"]
    B --> T["Trade (source of truth)"]
    A["TradingAccount (user-owned)"] --> AS["AccountStrategy (attachment)"]
    S --> AS
    T -->|post_save signal| AT["AccountTrade copies"]
    AS -->|active accounts| AT
    AS -->|"on create / activate: backfill"| AT
```

- Every `Trade` save triggers `sync_trade_to_accounts()` (in `trading/services/strategy_sync.py`): it writes/updates one `AccountTrade` for every active `AccountStrategy` following that trade's strategy.
- Creating or reactivating an `AccountStrategy` backfills all existing strategy trades into that account's `AccountTrade` ledger via `sync_strategy_to_account()`.
- Inactive attachments stop receiving new copies; existing copies remain.
- `POST /api/strategies/<slug>/copy/` calls `create_portfolio_from_strategy()`: creates a new user-owned `TradingAccount` (`is_strategy_source=False`), an active `AccountStrategy`, clones the strategy's bot instruments with auto-split paper capital/paused bots, and backfills its `AccountTrade` ledger. The detail page opens a modal asking for Paper Account Capital before creating it.

## 4. Seeded data after migration 0032

| Entity | Value |
|---|---|
| `Strategy` rows | `stddev`, `renko`, `multitime`, `ema`, `vwap` |
| Users | `nitin001`, `amolch001`, `amolch002` (password `password123`, non-staff) |
| Account ownership | `stddev` -> `nitin001`, `renko` -> `amolch001`, `multitime` -> `amolch002` |
| `AccountStrategy` | One link per existing account (allocated capital = sum of its bots' initial capital) |
| `AccountTrade` | Backfilled from all existing strategy `Trade` rows (611 copies at migration time) |
| `BotConfig` / `Trade` / `SignalLog` / `AIAnalysisLog` / `PortfolioSnapshot` | All existing rows tagged with their `Strategy` FK |
