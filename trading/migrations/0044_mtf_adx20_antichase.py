from django.db import migrations


def forwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="multi_timeframe"):
        params = dict(bot.strategy_params or {})
        params.update(
            {
                "adx_min": 20.0,
                "adx_min_entry": 20.0,
                "max_chase_atr": 2.0,
            }
        )
        bot.strategy_params = params
        bot.save(update_fields=["strategy_params", "updated_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("trading", "0043_mtf_daily_trend_filter"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
