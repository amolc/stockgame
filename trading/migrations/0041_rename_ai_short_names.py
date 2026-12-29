from django.db import migrations

SHORT_NAMES = {
    "stddev": ("Ai StdDev Regression", "StdDev Regression"),
    "renko": ("Ai Renko", "Renko"),
    "multitime": ("Ai Multi-Timeframe", "Multi-Timeframe"),
}


def forwards(apps, schema_editor):
    Strategy = apps.get_model("trading", "Strategy")
    for slug, (new, _old) in SHORT_NAMES.items():
        Strategy.objects.filter(slug=slug).update(short_name=new)


def backwards(apps, schema_editor):
    Strategy = apps.get_model("trading", "Strategy")
    for slug, (_new, old) in SHORT_NAMES.items():
        Strategy.objects.filter(slug=slug).update(short_name=old)


class Migration(migrations.Migration):
    dependencies = [
        ("trading", "0040_rename_ai_strategy_choices"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
