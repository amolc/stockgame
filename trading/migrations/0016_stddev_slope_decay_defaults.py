from django.db import migrations


NEW_STOP = 2.5
NEW_TRAIL_ARM = 1.25
NEW_TRAIL_GAP = 0.75
NEW_SLOPE_DECAY = 10.0
NEW_MID_CONFIRM = True

OLD_STOP = 1.25
OLD_LOCK = 0.9
OLD_LOCK_GAP = 0.05


def _num(value, fallback=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def forwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev"):
        params = dict(bot.strategy_params or {})
        params["stop_loss_sigma"] = NEW_STOP
        params["profit_lock_sigma"] = NEW_TRAIL_ARM
        params["profit_lock_gap_sigma"] = NEW_TRAIL_GAP
        params["slope_decay_deg"] = NEW_SLOPE_DECAY
        params["slope_exit_mid_confirm"] = NEW_MID_CONFIRM
        bot.strategy_params = params
        bot.save(update_fields=["strategy_params"])


def backwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev"):
        params = dict(bot.strategy_params or {})
        changed = False
        if _num(params.get("stop_loss_sigma")) == NEW_STOP:
            params["stop_loss_sigma"] = OLD_STOP
            changed = True
        if _num(params.get("profit_lock_sigma")) == NEW_TRAIL_ARM:
            params["profit_lock_sigma"] = OLD_LOCK
            changed = True
        if _num(params.get("profit_lock_gap_sigma")) == NEW_TRAIL_GAP:
            params["profit_lock_gap_sigma"] = OLD_LOCK_GAP
            changed = True
        if _num(params.get("slope_decay_deg")) == NEW_SLOPE_DECAY:
            params.pop("slope_decay_deg", None)
            changed = True
        if params.get("slope_exit_mid_confirm") is True:
            params.pop("slope_exit_mid_confirm", None)
            changed = True
        if changed:
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


class Migration(migrations.Migration):

    dependencies = [
        ("trading", "0015_tradingaccount_portfolio_margin"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]