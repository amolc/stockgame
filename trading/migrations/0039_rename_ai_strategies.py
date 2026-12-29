from django.db import migrations

RENAMES = {
    "stddev": ("Ai Standard Deviation Regression", "Standard Deviation Regression"),
    "renko": ("Ai Renko + HTF VWAP", "Renko + HTF VWAP"),
    "multitime": ("Ai Multi-Timeframe Trend", "Multi-Timeframe Trend"),
}


def forwards(apps, schema_editor):
    Strategy = apps.get_model("trading", "Strategy")
    for slug, (new, _old) in RENAMES.items():
        Strategy.objects.filter(slug=slug).update(name=new)


def backwards(apps, schema_editor):
    Strategy = apps.get_model("trading", "Strategy")
    for slug, (_new, old) in RENAMES.items():
        Strategy.objects.filter(slug=slug).update(name=old)


class Migration(migrations.Migration):
    dependencies = [
        ("trading", "0038_strategy_logic_version"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
