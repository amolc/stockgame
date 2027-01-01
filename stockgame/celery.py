import os
from celery import Celery
from celery.schedules import crontab

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "stockgame.settings")

app = Celery("stockgame")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

app.conf.beat_schedule = {
    "reconcile-active-bots-every-5m": {
        "task": "trading.tasks.reconcile_active_bots_task",
        "schedule": crontab(minute="*/5"),
    },
    # Offset from the cycle sweep so demo/live orders have settled before we
    # reconcile Paper/DB open trades against exchange positions.
    "sync-account-positions-every-5m": {
        "task": "trading.tasks.sync_account_positions_task",
        "schedule": crontab(minute="2,7,12,17,22,27,32,37,42,47,52,57"),
    },
    "log-portfolio-snapshots-daily": {
        "task": "trading.tasks.log_portfolio_snapshots_task",
        "schedule": crontab(minute=5, hour=0),
    },
    # The 3-hour report now owns strategy optimization: it feeds the report
    # context to the AI coach, validates changes on a holdout, applies the
    # winners and emails the improvement log. The legacy blanket optimizer is
    # left available as a manual command but removed from Beat to avoid churn.
    "strategy-report-every-3h": {
        "task": "trading.tasks.strategy_report_task",
        "schedule": crontab(minute=20, hour="*/3"),
    },
    "trade-open-emails": {
        "task": "trading.tasks.trade_open_emails_task",
        "schedule": crontab(minute="*/2"),
    },
    "trade-close-emails": {
        "task": "trading.tasks.trade_close_emails_task",
        "schedule": crontab(minute="1-59/2"),
    },
    "sitemap-refresh-every-6h": {
        "task": "trading.tasks.sitemap_refresh_task",
        "schedule": crontab(minute=20, hour="*/6"),
    },
    "post-strategy-cards-daily": {
        "task": "trading.tasks.post_strategy_cards_task",
        "schedule": crontab(minute=15, hour=9),
    },
}
