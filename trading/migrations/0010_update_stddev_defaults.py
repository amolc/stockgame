from django.db import migrations


OLD_DEVIATION = 0.7
OLD_MIN_DEGREE = 20.0
NEW_DEVIATION = 1.4
NEW_MIN_DEGREE = 35.0
NEW_LOCK_SIGMA = 1.0
NEW_LOCK_GAP = 0.1


def _to_float(value, fallback):
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def forwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev"):
        params = dict(bot.strategy_params or {})
        if "profit_lock_sigma" in params:
            continue
        if (
            _to_float(params.get("deviation_factor", OLD_DEVIATION), OLD_DEVIATION) == OLD_DEVIATION
            and _to_float(params.get("min_degree", OLD_MIN_DEGREE), OLD_MIN_DEGREE) == OLD_MIN_DEGREE
        ):
            params["deviation_factor"] = NEW_DEVIATION
            params["min_degree"] = NEW_MIN_DEGREE
            params["profit_lock_sigma"] = NEW_LOCK_SIGMA
            params["profit_lock_gap_sigma"] = NEW_LOCK_GAP
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


def backwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev"):
        params = dict(bot.strategy_params or {})
        if (
            _to_float(params.get("deviation_factor"), 0.0) == NEW_DEVIATION
            and _to_float(params.get("min_degree"), 0.0) == NEW_MIN_DEGREE
            and _to_float(params.get("profit_lock_sigma"), 0.0) == NEW_LOCK_SIGMA
            and _to_float(params.get("profit_lock_gap_sigma"), 0.0) == NEW_LOCK_GAP
        ):
            params["deviation_factor"] = OLD_DEVIATION
            params["min_degree"] = OLD_MIN_DEGREE
            params.pop("profit_lock_sigma", None)
            params.pop("profit_lock_gap_sigma", None)
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


class Migration(migrations.Migration):

    dependencies = [
        ("trading", "0009_botconfig_strategy_params_botconfig_strategy_type_and_more"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
