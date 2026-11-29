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
}
