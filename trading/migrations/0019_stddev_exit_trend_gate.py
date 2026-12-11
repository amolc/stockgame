from django.db import migrations


# exit_trend_gate modes:
# 0=off, 1=require slope flip, 2=require slope decay,
# 3=require degree below min_degree, 4=cut losers only (let winners ride)
GATE_BY_SYMBOL = {
    # (account_slug, symbol, interval): gate mode
    ("amol", "QQQUSDT", "15m"): 2,
    ("nitin", "ETHUSDT", "15m"): 4,
    ("nitin", "NVDAUSDT", "15m"): 4,
    ("amol", "ETHUSDT", "5m"): 4,
    ("amol", "NVDAUSDT", "5m"): 4,
}


def _account_slug(bot):
    try:
        return (bot.account.slug or "").lower() if bot.account_id else ""
    except Exception:
        return ""


def forwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev").select_related("account"):
        params = dict(bot.strategy_params or {})
        changed = False
        if "exit_trend_gate" not in params:
            params["exit_trend_gate"] = 0
            changed = True
        gate = GATE_BY_SYMBOL.get((_account_slug(bot), (bot.symbol or "").upper(), bot.interval))
        if gate is not None and int(params.get("exit_trend_gate", 0) or 0) != gate:
            params["exit_trend_gate"] = gate
            changed = True
        if changed:
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


def backwards(apps, schema_editor):
    BotConfig = apps.get_model("trading", "BotConfig")
    for bot in BotConfig.objects.filter(strategy_type="stddev").select_related("account"):
        params = dict(bot.strategy_params or {})
        gate = GATE_BY_SYMBOL.get((_account_slug(bot), (bot.symbol or "").upper(), bot.interval))
        if gate is not None and int(params.get("exit_trend_gate", 0) or 0) == gate:
            params.pop("exit_trend_gate", None)
            bot.strategy_params = params
            bot.save(update_fields=["strategy_params"])


class Migration(migrations.Migration):

    dependencies = [
        ("trading", "0018_aianalysislog"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
