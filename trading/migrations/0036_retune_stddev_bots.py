from django.db import migrations

# Audit fix: cross-confirmed VWAP entries only (no state/band override),
# wider sigma stop (handled in the strategy service), and no hard TP.
STDDEV_V2_PARAMS = {
    "vwap_state_entry": False,
    "band_cross_sigma": 0.0,
    "use_slope": False,
    "use_hard_target": False,
}


def retune_stddev_bots(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev"):
        params = dict(bot.strategy_params or {})
        params.update(STDDEV_V2_PARAMS)
        bot.strategy_params = params
        bot.save(update_fields=["strategy_params", "updated_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("trading", "0035_retune_mtf_bots"),
    ]

    operations = [
        migrations.RunPython(retune_stddev_bots, migrations.RunPython.noop),
    ]
