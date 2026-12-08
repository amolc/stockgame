from django.db import migrations


SLOPE_LOOKBACK = 50
TRAIL_SIGMA = 1.0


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
        if params.get("slope_lookback") is None:
            params["slope_lookback"] = SLOPE_LOOKBACK
            changed = True
        if params.get("trail_sigma") is None:
            params["trail_sigma"] = TRAIL_SIGMA
            changed = True
        if changed:
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


def backwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev"):
        params = dict(bot.strategy_params or {})
        changed = False
        if _num(params.get("slope_lookback")) == SLOPE_LOOKBACK:
            params.pop("slope_lookback", None)
            changed = True
        if _num(params.get("trail_sigma")) == TRAIL_SIGMA:
            params.pop("trail_sigma", None)
            changed = True
        if changed:
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


class Migration(migrations.Migration):

    dependencies = [
        ("trading", "0012_alter_trade_notes"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
