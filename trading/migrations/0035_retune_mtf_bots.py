from django.db import migrations

# Risk/entry parameters validated on 6,000 15m candles per symbol
# (train on the first 4,500 bars, out-of-sample check on the last 1,500).
MTF_V2_PARAMS = {
    "rsi_long_high": 68.0,
    "rsi_short_low": 32.0,
    "adx_min_entry": 16.0,
    "adx_max_entry": 32.0,
    "sl_atr_mult": 3.0,
    "trail_atr_mult": 5.0,
    "trail_arm_r": 1.0,
    "breakeven_r": 1.0,
    "use_ema_exit": False,
    "tp_r": 3.0,
}


def retune_mtf_bots(apps, schema_editor):
    """Apply the audited MTF risk settings to existing multi-timeframe bots."""
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="multi_timeframe"):
        params = dict(bot.strategy_params or {})
        params.update(MTF_V2_PARAMS)
        if params.get("mtf_mode") == "donchian":
            params["mtf_mode"] = "momentum"
        bot.strategy_params = params
        bot.save(update_fields=["strategy_params", "updated_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("trading", "0034_contactinquiry"),
    ]

    operations = [
        migrations.RunPython(retune_mtf_bots, migrations.RunPython.noop),
    ]
