from django.db import migrations


def forwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="multi_timeframe"):
        params = dict(bot.strategy_params or {})
        params.update(
            {
                "use_htf_filter": True,
                "htf_timeframe": "1d",
                "htf_ema_fast": 20,
                "htf_ema_slow": 50,
            }
        )
        bot.strategy_params = params
        bot.save(update_fields=["strategy_params", "updated_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("trading", "0042_mtf_adx16"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
