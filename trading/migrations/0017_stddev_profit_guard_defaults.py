from django.db import migrations


NEW_ARM = 1.0
NEW_GIVEBACK = 0.5
NEW_MIN_DEGREE = 45.0
NEW_SLOPE_DECAY = 20.0

OLD_MIN_DEGREE = 35.0
OLD_SLOPE_DECAY = 10.0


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
        if "profit_arm_sigma" not in params:
            params["profit_arm_sigma"] = NEW_ARM
            changed = True
        if "profit_giveback_sigma" not in params:
            params["profit_giveback_sigma"] = NEW_GIVEBACK
            changed = True
        if _num(params.get("min_degree")) == OLD_MIN_DEGREE:
            params["min_degree"] = NEW_MIN_DEGREE
            changed = True
        if _num(params.get("slope_decay_deg")) == OLD_SLOPE_DECAY:
            params["slope_decay_deg"] = NEW_SLOPE_DECAY
            changed = True
        if changed:
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


def backwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev"):
        params = dict(bot.strategy_params or {})
        changed = False
        if _num(params.get("profit_arm_sigma")) == NEW_ARM:
            params.pop("profit_arm_sigma", None)
            changed = True
        if _num(params.get("profit_giveback_sigma")) == NEW_GIVEBACK:
            params.pop("profit_giveback_sigma", None)
            changed = True
        if _num(params.get("min_degree")) == NEW_MIN_DEGREE:
            params["min_degree"] = OLD_MIN_DEGREE
            changed = True
        if _num(params.get("slope_decay_deg")) == NEW_SLOPE_DECAY:
            params["slope_decay_deg"] = OLD_SLOPE_DECAY
            changed = True
        if changed:
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


class Migration(migrations.Migration):

    dependencies = [
        ("trading", "0016_stddev_slope_decay_defaults"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
