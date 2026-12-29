"""Backtest multi-timeframe bots on Binance 15m candles.

Runs the same exit engine used by live trading over three windows:

* train  - everything except the last ``--test-limit`` bars
* test   - the most recent ``--test-limit`` bars (out-of-sample)
* recent - the last ``--recent-limit`` bars (the current regime)

This is the reproducible check used to validate parameter changes.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from trading.models import BotConfig
from trading.services.binance_service import BinanceService
from trading.services.multi_timeframe_strategy_service import (
    DEFAULTS,
    MultiTimeframeStrategyService as MTF,
)


def _metrics(result):
    closed = [t for t in result["recent_trades"] if t.get("status") == "CLOSED"]
    returns = [t["pnl"] / t["cost"] for t in closed if t.get("cost")]
    wins = [r for r in returns if r > 0]
    losses = [r for r in returns if r < 0]
    gross_win = sum(wins)
    gross_loss = -sum(losses)
    return {
        "trades": len(closed),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else 0.0,
        "net_pct": round(sum(returns) * 100, 2),
        "profit_factor": round(
            (gross_win / gross_loss) if gross_loss else (999.0 if gross_win else 0.0), 2
        ),
        "avg_win_pct": round(sum(wins) / len(wins) * 100, 3) if wins else 0.0,
        "avg_loss_pct": round(sum(losses) / len(losses) * 100, 3) if losses else 0.0,
    }


class Command(BaseCommand):
    help = "Backtest the multi-timeframe strategy on train / out-of-sample / recent windows."

    def add_arguments(self, parser):
        parser.add_argument("--symbols", default="", help="Comma-separated symbols (default: MTF bots).")
        parser.add_argument("--limit", type=int, default=6000, help="Total 15m candles to fetch.")
        parser.add_argument("--test-limit", type=int, default=1500, help="Out-of-sample window size.")
        parser.add_argument("--recent-limit", type=int, default=500, help="Most-recent regime window size.")
        parser.add_argument("--fee", type=float, default=0.0005, help="Fee per side (0.0005 = 0.05%%).")
        parser.add_argument("--mode", default="", help="Override mtf_mode, e.g. momentum.")
        parser.add_argument("--json", action="store_true", help="Print JSON instead of a table.")

    def handle(self, *args, **options):
        symbols = [s.strip().upper() for s in options["symbols"].split(",") if s.strip()]
        bots = list(BotConfig.objects.filter(strategy_type="multi_timeframe").order_by("id"))
        if symbols:
            bot_map = {b.symbol.upper(): b for b in bots}
            targets = [(sym, bot_map.get(sym)) for sym in symbols]
        else:
            if not bots:
                raise CommandError("No multi_timeframe bots found. Pass --symbols.")
            targets = [(b.symbol.upper(), b) for b in bots]

        client = BinanceService(
            allow_env_credentials=False, demo=False, testnet=False, market="futures"
        )
        cache = {}
        limit = max(int(options["limit"]), 200)
        test_limit = min(int(options["test_limit"]), limit // 2)
        recent_limit = min(int(options["recent_limit"]), test_limit)
        payload = []

        for symbol, bot in targets:
            if symbol not in cache:
                try:
                    cache[symbol] = client.fetch_klines_history(symbol, "15m", limit=limit)
                except Exception as exc:
                    raise CommandError(f"Could not fetch {symbol}: {exc}")
            df = cache[symbol]
            params = {**DEFAULTS, **(dict(bot.strategy_params or {}) if bot else {})}
            if options["mode"]:
                params["mtf_mode"] = options["mode"]
            fee = float(bot.fee_pct) if bot and bot.fee_pct is not None else options["fee"]

            train = df.iloc[:-test_limit]
            test = df.iloc[-test_limit:]
            recent = df.tail(recent_limit)
            row = {
                "symbol": symbol,
                "mode": params.get("mtf_mode", "auto"),
                "train": _metrics(MTF.run_backtest(train, symbol, fee_pct=fee, **params)),
                "test": _metrics(MTF.run_backtest(test, symbol, fee_pct=fee, **params)),
                "recent": _metrics(MTF.run_backtest(recent, symbol, fee_pct=fee, **params)),
            }
            payload.append(row)

            if not options["json"]:
                self.stdout.write(
                    f"{symbol:10} mode={row['mode']:9} "
                    f"train {row['train']['trades']:4}t {row['train']['win_rate']:5.1f}% "
                    f"{row['train']['net_pct']:+8.2f}% | "
                    f"test {row['test']['trades']:4}t {row['test']['win_rate']:5.1f}% "
                    f"{row['test']['net_pct']:+8.2f}% | "
                    f"recent {row['recent']['trades']:4}t {row['recent']['win_rate']:5.1f}% "
                    f"{row['recent']['net_pct']:+8.2f}%"
                )

        if options["json"]:
            self.stdout.write(json.dumps(payload, indent=2))
