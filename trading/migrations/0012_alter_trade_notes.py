from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("trading", "0011_stddev_tight_stop_defaults"),
    ]

    operations = [
        migrations.AlterField(
            model_name="trade",
            name="notes",
            field=models.TextField(blank=True, default=""),
        ),
    ]
