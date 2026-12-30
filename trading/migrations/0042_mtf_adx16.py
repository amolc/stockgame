from django.db import migrations


def forwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="multi_timeframe"):
        params = dict(bot.strategy_params or {})
        params["adx_min"] = 16.0
        params["adx_min_entry"] = 16.0
        bot.strategy_params = params
        bot.save(update_fields=["strategy_params", "updated_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("trading", "0041_rename_ai_short_names"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
