from django.db import migrations


NEW_STOP = 1.25
NEW_LOCK = 0.9
NEW_LOCK_GAP = 0.05
OLD_LOCK = 1.0
OLD_LOCK_GAP = 0.1


def _num(value, fallback=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def forwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev"):
        params = dict(bot.strategy_params or {})
        changed = False
        if "stop_loss_sigma" not in params:
            params["stop_loss_sigma"] = NEW_STOP
            changed = True
        if "profit_lock_sigma" not in params:
            params["profit_lock_sigma"] = NEW_LOCK
            params["profit_lock_gap_sigma"] = NEW_LOCK_GAP
            changed = True
        elif (
            _num(params.get("profit_lock_sigma")) == OLD_LOCK
            and _num(params.get("profit_lock_gap_sigma")) == OLD_LOCK_GAP
        ):
            params["profit_lock_sigma"] = NEW_LOCK
            params["profit_lock_gap_sigma"] = NEW_LOCK_GAP
            changed = True
        if changed:
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


def backwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev"):
        params = dict(bot.strategy_params or {})
        changed = False
        if _num(params.get("stop_loss_sigma")) == NEW_STOP:
            params.pop("stop_loss_sigma", None)
            changed = True
        if (
            _num(params.get("profit_lock_sigma")) == NEW_LOCK
            and _num(params.get("profit_lock_gap_sigma")) == NEW_LOCK_GAP
        ):
            params["profit_lock_sigma"] = OLD_LOCK
            params["profit_lock_gap_sigma"] = OLD_LOCK_GAP
            changed = True
        if changed:
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


class Migration(migrations.Migration):

    dependencies = [
        ("trading", "0010_update_stddev_defaults"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
