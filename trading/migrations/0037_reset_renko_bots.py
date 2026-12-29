from django.db import migrations

# Audit fix: the per-symbol Renko parameters were over-tuned (brick multipliers
# from 0.82 to 2.82, 4-brick entries, disabled stops) and produced churning
# losses. Reset them to the strategy defaults validated over the full window.
RENKO_V2_PARAMS = {
    "renko_timeframe": "3min",
    "brick_multiplier": 2.0,
    "entry_bricks": 2,
    "exit_bricks": 2,
    "htf_vwap_timeframe": "15min",
    "htf_vwap_window": 18,
    "entry_vwap_window": 18,
    "tp_atr_mult": 0.0,
    "sl_atr_mult": 0.0,
    "breakeven_wait_min": 0,
    "breakeven_min_bricks": 0.25,
    "stop_loss_bricks": 2.0,
    "profit_arm_bricks": 2.0,
    "profit_giveback_bricks": 1.0,
    "max_entry_dist_bricks": 0.0,
}


def reset_renko_bots(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="renko"):
        params = dict(bot.strategy_params or {})
        params.update(RENKO_V2_PARAMS)
        bot.strategy_params = params
        bot.save(update_fields=["strategy_params", "updated_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("trading", "0036_retune_stddev_bots"),
    ]

    operations = [
        migrations.RunPython(reset_renko_bots, migrations.RunPython.noop),
    ]
