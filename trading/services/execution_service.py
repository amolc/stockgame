import logging
import subprocess
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Optional
from binance.client import Client
from django.db import transaction
from trading.models import BotConfig, Trade, SignalLog
from trading.services.binance_service import BinanceService

logger = logging.getLogger(__name__)


def _append_error(existing: str, new: str) -> str:
    return f"{existing} | {new}" if existing else new


def _resolve_code_version() -> str:
    """Resolve a short code version tag (strategy version + git SHA) once at import time."""
    tag = "v3.2"
    try:
        repo_root = Path(__file__).resolve().parents[2]
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_root),
            stderr=subprocess.DEVNULL,
            timeout=2,
        ).decode().strip()
        if sha:
            return f"{tag}@{sha}"
    except Exception:
        pass
    return tag


class ExecutionService:
    """
    Executes strategy signals as long/short futures positions.

    - BUY  : close any SHORT, then open LONG.
    - SELL : close any LONG, then open SHORT.
    Repeated polls on the same closed candle are ignored.
    """

    _CODE_VERSION = _resolve_code_version()

    @staticmethod
    def _is_binance_backed(trade: Trade) -> bool:
        """True when the open trade was actually placed on Binance (has an order id in notes)."""
        notes = trade.notes or ""
        return "Binance #" in notes or "Demo #" in notes

    @staticmethod
    def _is_demo_mirrored(trade: Trade) -> bool:
        """True when the open trade has a mirrored order on the Demo/Testnet account."""
        return "Demo #" in (trade.notes or "")

    @classmethod
    def sync_open_position_to_binance(
        cls,
        bot_config: BotConfig,
        binance: Optional[BinanceService] = None,
        price: Optional[Decimal] = None,
    ) -> tuple[bool, str]:
        """
        Adopt an existing local OPEN trade onto Binance when a bot is switched to LIVE.

        Paper trades only exist in the database. Without this step, switching a bot
        to LIVE leaves a phantom position that blocks new entries and cannot be
        closed with a reduce-only order. This places a matching market order and
        rewrites the trade with the real exchange fill details.
        """
        if bot_config.mode != "LIVE":
            return True, ""

        open_trade = Trade.objects.filter(bot_config=bot_config, status='OPEN').first()
        if open_trade is None or cls._is_binance_backed(open_trade):
            return True, ""

        if binance is None:
            binance = BinanceService.for_bot(bot_config)
        if not binance.is_authenticated:
            return False, (
                f"{open_trade.side} position sync failed: Bot mode is LIVE but "
                "BINANCE_API_KEY/SECRET are missing."
            )

        side = Client.SIDE_BUY if open_trade.side == "LONG" else Client.SIDE_SELL
        binance.set_leverage(bot_config.symbol)
        quantity = binance.round_quantity(bot_config.symbol, open_trade.quantity)
        if quantity <= 0:
            return False, (
                f"{open_trade.side} position sync ignored: Rounded order quantity is 0 "
                f"for Trade #{open_trade.id}."
            )

        try:
            res = binance.place_market_order(bot_config.symbol, side, quantity)
        except Exception as exc:
            logger.exception("Failed to sync Trade #%s to Binance", open_trade.id)
            return False, f"{open_trade.side} position sync to Binance failed: {exc}"

        order_id = res.get("orderId")
        order_ref = order_id if order_id is not None else "unknown"
        old_cost = open_trade.cost
        new_cost = old_cost

        if res.get("executedQty") and float(res["executedQty"]) > 0:
            quantity = Decimal(str(res["executedQty"]))
        if res.get("cummulativeQuoteQty") and float(res["cummulativeQuoteQty"]) > 0:
            new_cost = Decimal(str(res["cummulativeQuoteQty"]))
        fill_price = new_cost / quantity if quantity else (price or open_trade.entry_price)

        with transaction.atomic():
            open_trade.quantity = quantity
            open_trade.cost = new_cost
            open_trade.entry_price = fill_price
            sync_note = f"Synced to Binance #{order_ref} @ ${fill_price:,.2f}"
            open_trade.notes = f"{open_trade.notes}\n{sync_note}" if open_trade.notes else sync_note
            open_trade.save()

            # The paper entry deducted old_cost from cash; reconcile to the real fill.
            bot_config.current_cash += old_cost - new_cost
            bot_config.save(update_fields=['current_cash', 'updated_at'])

        return True, (
            f"Synced existing {open_trade.side} position (Trade #{open_trade.id}) to "
            f"Binance #{order_ref}: {quantity} {bot_config.symbol} @ ${fill_price:,.2f}"
        )

    @classmethod
    def sync_open_position_to_demo(
        cls,
        bot_config: BotConfig,
        binance: Optional[BinanceService] = None,
        price: Optional[Decimal] = None,
    ) -> tuple[bool, str]:
        """
        Mirror an existing local PAPER position onto the Demo/Testnet account.

        PAPER bots keep their own simulated accounting. When mirroring is enabled,
        any open paper trade that was created before mirroring was switched on is
        copied to the demo account once, so subsequent closes are reduce-only safe.
        """
        is_demo_bot = bot_config.mode == "DEMO" or (
            bot_config.mode == "PAPER" and getattr(bot_config, "mirror_to_demo", False)
        )
        if not is_demo_bot:
            return True, ""
        if binance is None or not binance.is_authenticated or not binance.is_demo:
            return True, ""

        open_trade = Trade.objects.filter(bot_config=bot_config, status='OPEN').first()
        if open_trade is None or cls._is_binance_backed(open_trade):
            return True, ""

        side = Client.SIDE_BUY if open_trade.side == "LONG" else Client.SIDE_SELL
        binance.set_leverage(bot_config.symbol)
        quantity = binance.round_quantity(bot_config.symbol, open_trade.quantity)
        if quantity <= 0:
            return False, (
                f"{open_trade.side} demo mirror ignored: Rounded order quantity is 0 "
                f"for Trade #{open_trade.id}."
            )

        try:
            res = binance.place_market_order(bot_config.symbol, side, quantity)
        except Exception as exc:
            logger.exception("Failed to mirror Trade #%s to demo", open_trade.id)
            return False, f"{open_trade.side} demo mirror failed: {exc}"

        order_id = res.get("orderId")
        order_ref = order_id if order_id is not None else "unknown"

        mirror_note = f"Mirrored to Demo #{order_ref}"
        open_trade.notes = f"{open_trade.notes}\n{mirror_note}" if open_trade.notes else mirror_note
        open_trade.save(update_fields=["notes"])

        return True, (
            f"Mirrored existing {open_trade.side} position (Trade #{open_trade.id}) to "
            f"Demo #{order_ref}: {quantity} {bot_config.symbol}"
        )

    @classmethod
    def sync_exchange_to_paper(
        cls,
        account,
        binance: Optional[BinanceService] = None,
    ) -> dict:
        """Close any open Demo/Exchange positions that are closed (or smaller) in Paper/DB."""
        if account.environment == "PAPER" or not account.has_credentials:
            return {"ok": False, "error": "Account is Paper or missing API credentials."}
        if binance is None:
            binance = BinanceService.from_account(account)
        if not binance.is_authenticated:
            return {"ok": False, "error": "Binance client is not authenticated."}
        if binance.market != "futures" or binance.portfolio_margin:
            return {"ok": True, "closed": [], "trimmed": [], "errors": []}

        try:
            raw_list = binance.client.futures_position_information()
        except Exception as exc:
            logger.exception("Failed to fetch futures positions for sync on account %s", account.id)
            return {"ok": False, "error": f"Failed to fetch exchange positions: {exc}"}

        db_net_by_sym: dict[str, Decimal] = {}
        open_trades = Trade.objects.filter(
            bot_config__account=account, status="OPEN"
        ).select_related("bot_config")
        for tr in open_trades:
            bot = tr.bot_config
            if not (bot.mode in ("DEMO", "LIVE") or getattr(bot, "mirror_to_demo", False) or getattr(bot, "execute_live", False)):
                continue
            sym = tr.symbol.upper()
            signed = tr.quantity if tr.side == "LONG" else -tr.quantity
            db_net_by_sym[sym] = db_net_by_sym.get(sym, Decimal("0")) + signed

        closed = []
        trimmed = []
        errors = []
        for p in raw_list:
            amt = Decimal(str(p.get("positionAmt", 0) or 0))
            if amt == 0:
                continue
            sym = (p.get("symbol") or "").upper()
            db_amt = db_net_by_sym.get(sym, Decimal("0"))
            # Determine excess on exchange relative to Paper/DB
            if db_amt == 0:
                close_side = Client.SIDE_SELL if amt > 0 else Client.SIDE_BUY
                close_qty = binance.round_quantity(sym, abs(amt))
                kind = "closed"
            elif (amt > 0 and db_amt > 0 and amt > db_amt) or (amt < 0 and db_amt < 0 and abs(amt) > abs(db_amt)):
                excess = abs(amt) - abs(db_amt)
                close_side = Client.SIDE_SELL if amt > 0 else Client.SIDE_BUY
                close_qty = binance.round_quantity(sym, excess)
                kind = "trimmed"
            elif (amt > 0 and db_amt < 0) or (amt < 0 and db_amt > 0):
                close_side = Client.SIDE_SELL if amt > 0 else Client.SIDE_BUY
                close_qty = binance.round_quantity(sym, abs(amt))
                kind = "closed"
            else:
                continue

            if close_qty <= 0:
                continue
            try:
                res = binance.place_market_order(sym, close_side, close_qty, reduce_only=True)
                oid = res.get("orderId")
                entry = f"{sym} ({close_side} {close_qty} #{oid})"
                if kind == "closed":
                    closed.append(entry)
                else:
                    trimmed.append(entry)
            except Exception as exc:
                logger.exception("Failed to close orphan/excess %s on account %s", sym, account.id)
                errors.append(f"{sym}: {exc}")

        return {
            "ok": len(errors) == 0,
            "closed": closed,
            "trimmed": trimmed,
            "errors": errors,
        }

    @classmethod
    def reconcile_account_positions(
        cls,
        account,
        binance: Optional[BinanceService] = None,
        adopt: bool = True,
    ) -> dict:
        """Reconcile DB OPEN trades with authoritative Binance exchange positions.

        ``adopt=False`` only closes mirrored trades that vanished from the
        exchange; it never creates paper trades from exchange-only positions.
        """
        from django.utils import timezone
        if account.environment == "PAPER" or not account.has_credentials:
            return {"ok": False, "error": "Account is Paper or missing API credentials."}
        if binance is None:
            binance = BinanceService.from_account(account)
        if not binance.is_authenticated:
            return {"ok": False, "error": "Binance client is not authenticated."}

        exch_by_sym = {}
        try:
            if binance.market == "futures" and not binance.portfolio_margin:
                raw_list = binance.client.futures_position_information()
                for p in raw_list:
                    amt = float(p.get("positionAmt", 0) or 0)
                    if amt == 0:
                        continue
                    sym = (p.get("symbol") or "").upper()
                    exch_by_sym[sym] = {
                        "symbol": sym,
                        "side": "LONG" if amt > 0 else "SHORT",
                        "qty": Decimal(str(abs(amt))),
                        "entry_price": Decimal(str(p.get("entryPrice", 0) or 0)),
                        "mark_price": Decimal(str(p.get("markPrice", 0) or 0)),
                    }
            else:
                for p in binance.get_exchange_positions():
                    sym = (p.get("symbol") or "").upper()
                    qty = Decimal(str(p.get("qty", 0) or 0))
                    if qty <= 0:
                        continue
                    exch_by_sym[sym] = {
                        "symbol": sym,
                        "side": (p.get("side") or "LONG").upper(),
                        "qty": qty,
                        "entry_price": Decimal(str(p.get("entry_price", 0) or 0)),
                        "mark_price": Decimal(str(p.get("mark_price", 0) or 0)),
                    }
        except Exception as exc:
            logger.exception("Failed to fetch exchange positions for account %s", account.id)
            return {"ok": False, "error": f"Failed to fetch exchange positions: {exc}"}

        bots_by_sym = {}
        for b in BotConfig.objects.filter(account=account).order_by("id"):
            bots_by_sym.setdefault(b.symbol.upper(), b)

        open_trades = list(
            Trade.objects.filter(bot_config__account=account, status="OPEN")
            .select_related("bot_config")
        )
        closed_symbols = []
        opened_symbols = []
        updated_symbols = []

        now_ts = timezone.now()
        with transaction.atomic():
            active_db_syms = set()
            for tr in open_trades:
                bot = tr.bot_config
                is_exchange_backed = bot.mode in ("DEMO", "LIVE") or getattr(bot, "mirror_to_demo", False)
                if not is_exchange_backed:
                    continue
                sym = tr.symbol.upper()
                ex = exch_by_sym.get(sym)
                was_mirrored = cls._is_binance_backed(tr)
                if ex is None or ex["side"] != tr.side:
                    if not was_mirrored:
                        # Paper-only position (e.g. a symbol not listed on the
                        # demo/testnet). It was never placed on the exchange, so
                        # keep it open: paper is the validation venue.
                        active_db_syms.add(sym)
                        continue
                    exit_p = ex["mark_price"] if (ex and ex["mark_price"] > 0) else None
                    if exit_p is None:
                        try:
                            lp = binance.get_live_price(sym)
                            exit_p = Decimal(str(lp)) if lp else tr.entry_price
                        except Exception:
                            exit_p = tr.entry_price
                    qty = tr.quantity
                    cost = tr.cost
                    fee_pct = bot.fee_pct
                    entry_fee = cost * fee_pct
                    exit_fee = qty * exit_p * fee_pct
                    if tr.side == "LONG":
                        pnl = qty * exit_p - cost - entry_fee - exit_fee
                        net_rev = cost + pnl
                    else:
                        pnl = (tr.entry_price - exit_p) * qty - entry_fee - exit_fee
                        net_rev = cost + pnl
                    pnl_pct = (pnl / cost * Decimal("100.0")) if cost else Decimal("0.00")
                    tr.status = "CLOSED"
                    tr.exit_time = now_ts
                    tr.exit_price = exit_p
                    tr.net_revenue = net_rev
                    tr.pnl = pnl
                    tr.pnl_pct = pnl_pct
                    tr.is_win = pnl > 0
                    tr.notes = (tr.notes or "") + f"\n[Synced: Position closed on Exchange @ ${exit_p:,.2f}]"
                    tr.save()
                    bot.current_cash += net_rev
                    bot.save(update_fields=["current_cash", "updated_at"])
                    closed_symbols.append(f"{sym} (#{tr.id})")
                else:
                    active_db_syms.add(sym)
                    if was_mirrored and abs(tr.quantity - ex["qty"]) > Decimal("0.00001"):
                        old_cost = tr.cost
                        new_cost = ex["qty"] * tr.entry_price * (Decimal("1") + Decimal(bot.fee_pct or 0))
                        tr.quantity = ex["qty"]
                        tr.cost = new_cost
                        tr.notes = (tr.notes or "") + f"\n[Synced: Qty adjusted to Exchange {ex['qty']}]"
                        tr.save(update_fields=["quantity", "cost", "notes"])
                        bot.current_cash += old_cost - new_cost
                        bot.save(update_fields=["current_cash", "updated_at"])
                        updated_symbols.append(f"{sym} ({ex['qty']})")

            for sym, ex in exch_by_sym.items():
                if not adopt:
                    break
                if sym in active_db_syms:
                    continue
                bot = bots_by_sym.get(sym)
                if bot is None:
                    continue
                if not (bot.mode in ("DEMO", "LIVE") or getattr(bot, "mirror_to_demo", False)):
                    continue
                spend = ex["qty"] * ex["entry_price"] * (Decimal("1") + Decimal(bot.fee_pct or 0))
                Trade.objects.create(
                    bot_config=bot,
                    symbol=sym,
                    status="OPEN",
                    side=ex["side"],
                    entry_time=now_ts,
                    entry_price=ex["entry_price"],
                    quantity=ex["qty"],
                    cost=spend,
                    notes=f"Synced from Exchange ({account.environment}) | {ex['side']} {ex['qty']} @ ${ex['entry_price']:,.2f}",
                )
                bot.current_cash -= spend
                bot.save(update_fields=["current_cash", "updated_at"])
                opened_symbols.append(f"{sym} ({ex['side']} {ex['qty']})")

        return {
            "ok": True,
            "closed": closed_symbols,
            "opened": opened_symbols,
            "updated": updated_symbols,
            "exchange_count": len(exch_by_sym),
        }

    @staticmethod
    def _strategy_label(bot_config: BotConfig) -> str:
        strat = getattr(bot_config, "strategy_type", "ema") or "ema"
        if strat == "stddev":
            return "StdDev"
        if strat == "vwap":
            return "VWAP"
        if strat == "vwap_both":
            return "VWAP L+S"
        if strat == "renko":
            return "Renko"
        if strat == "multi_timeframe":
            mode = (bot_config.strategy_params or {}).get("mtf_mode", "auto")
            return f"MTF {mode}"
        return f"EMA {bot_config.fast_ema_period}>{bot_config.slow_ema_period}"

    @staticmethod
    def _apply_trailing_note(
        open_trade: Trade,
        trailing_note: str,
        max_entries: int = 2,
        max_len: int = 2000,
    ) -> None:
        """Append a changed trailing/stop decision to the trade notes.

        Only real state changes are recorded (identical consecutive summaries are
        skipped) so the notes become a compact audit trail of trailing decisions
        rather than a log that grows on every poll.
        """
        trailing_note = (trailing_note or "").strip()
        if not trailing_note:
            return
        if not trailing_note.startswith("Trail:"):
            trailing_note = f"Trail: {trailing_note}"
        notes = open_trade.notes or ""
        lines = notes.split("\n") if notes else []
        trail_lines = [line for line in lines if line.startswith("Trail:")]
        if trail_lines and trail_lines[-1] == trailing_note:
            return
        base_lines = [line for line in lines if not line.startswith("Trail:") and not line.startswith("Hold:") and line.strip()]
        trail_lines.append(trailing_note)
        trail_lines = trail_lines[-max_entries:]
        new_notes = "\n".join(base_lines + trail_lines)
        if len(new_notes) > max_len:
            new_notes = new_notes[-max_len:]
        open_trade.notes = new_notes
        open_trade.save(update_fields=["notes"])

    @staticmethod
    def _env_client(bot_config: BotConfig, env: str) -> Optional[BinanceService]:
        """Build a client for a specific environment of the bot's account, if configured."""
        account = getattr(bot_config, "account", None)
        if account is None:
            return None
        if env == "LIVE":
            return BinanceService.for_account_env(account, "LIVE") if account.has_live_credentials else None
        return BinanceService.for_account_env(account, "DEMO") if account.has_demo_credentials else None

    @staticmethod
    def _open_position(
        bot_config: BotConfig,
        binance: Optional[BinanceService],
        side: str,
        price: Decimal,
        quantity: Decimal,
        spend: Decimal,
        candle_time,
        mirror: bool = False,
        reason: str = "",
        execute_live: bool = False,
        stop_distance: Optional[float] = None,
        target_distance: Optional[float] = None,
    ) -> tuple[bool, str]:
        is_live = bot_config.mode == "LIVE"
        order_side = Client.SIDE_BUY if side == "LONG" else Client.SIDE_SELL
        binance_order_id = None
        demo_order_id = None
        live_order_id = None
        mirror_error = ""

        if is_live:
            if binance is None:
                binance = BinanceService.for_bot(bot_config)
            if not binance.is_authenticated:
                return False, f"{side} signal failed: Bot mode is LIVE but BINANCE_API_KEY/SECRET are missing."

            binance.set_leverage(bot_config.symbol)
            quantity = binance.round_quantity(bot_config.symbol, quantity)
            if quantity <= 0:
                return False, f"{side} signal ignored: Rounded order quantity is 0 for ${spend:.2f} {bot_config.symbol}."

            res = binance.place_market_order(bot_config.symbol, order_side, quantity)
            binance_order_id = res.get("orderId")
            if res.get("executedQty") and float(res["executedQty"]) > 0:
                quantity = Decimal(str(res["executedQty"]))
            if res.get("cummulativeQuoteQty") and float(res["cummulativeQuoteQty"]) > 0:
                spend = Decimal(str(res["cummulativeQuoteQty"]))
                price = spend / quantity if quantity else price

        demo_client = binance if (binance is not None and binance.is_authenticated and binance.is_demo) else ExecutionService._env_client(bot_config, "DEMO")
        if mirror and demo_client is not None:
            demo_client.set_leverage(bot_config.symbol)
            mirror_qty = demo_client.round_quantity(bot_config.symbol, quantity)
            if mirror_qty <= 0:
                mirror_error = f"Demo mirror skipped: rounded quantity is 0 for {bot_config.symbol}."
            else:
                filter_res = demo_client.validate_futures_order(bot_config.symbol, mirror_qty, price)
                if isinstance(filter_res, tuple) and len(filter_res) == 2:
                    ok_filter, filter_err = filter_res
                else:
                    ok_filter, filter_err = True, ""
                if not ok_filter:
                    mirror_error = f"Demo mirror skipped: {filter_err}"
                else:
                    try:
                        res = demo_client.place_market_order(bot_config.symbol, order_side, mirror_qty)
                        demo_order_id = res.get("orderId")
                    except Exception as exc:
                        logger.exception("Failed to mirror %s %s open to demo", bot_config.symbol, side)
                        mirror_error = f"Demo mirror failed: {exc}"

        if execute_live and not is_live:
            live_client = ExecutionService._env_client(bot_config, "LIVE")
            if live_client is not None:
                try:
                    live_client.set_leverage(bot_config.symbol)
                    live_qty = live_client.round_quantity(bot_config.symbol, quantity)
                    if live_qty <= 0:
                        mirror_error = _append_error(mirror_error, "Live mirror skipped: rounded quantity is 0.")
                    else:
                        filter_res = live_client.validate_futures_order(bot_config.symbol, live_qty, price)
                        ok_filter, filter_err = filter_res if isinstance(filter_res, tuple) and len(filter_res) == 2 else (True, "")
                        if not ok_filter:
                            mirror_error = _append_error(mirror_error, f"Live mirror skipped: {filter_err}")
                        else:
                            res = live_client.place_market_order(bot_config.symbol, order_side, live_qty)
                            live_order_id = res.get("orderId")
                except Exception as exc:
                    logger.exception("Failed to mirror %s %s open to live", bot_config.symbol, side)
                    mirror_error = _append_error(mirror_error, f"Live mirror failed: {exc}")

        tags: list[str] = []
        if binance_order_id:
            tags.append(f"Binance #{binance_order_id}")
        if demo_order_id:
            tags.append(f"Demo #{demo_order_id}")
        if live_order_id:
            tags.append(f"Binance #{live_order_id}")
        if binance_order_id:
            mode_tag = " | ".join(tags)
        elif tags:
            mode_tag = "Paper | " + " | ".join(tags)
        else:
            mode_tag = "Paper"
        strat_lbl = ExecutionService._strategy_label(bot_config)
        stop_price = None
        if stop_distance and float(stop_distance) > 0:
            dist = Decimal(str(stop_distance))
            candidate = (price - dist) if side == "LONG" else (price + dist)
            if candidate > 0:
                stop_price = candidate
        target_price = None
        if target_distance and float(target_distance) > 0:
            tdist = Decimal(str(target_distance))
            tcand = (price + tdist) if side == "LONG" else (price - tdist)
            if tcand > 0:
                target_price = tcand
        note_text = f"Auto {side} BUY ({mode_tag}) [{strat_lbl}]"
        if reason:
            note_text = f"{note_text} | {reason}"
        if stop_price is not None:
            note_text = f"{note_text} | Vol stop ${stop_price:,.2f}"
        plan_bits = []
        if target_price is not None:
            plan_bits.append(f"TP ${float(target_price):,.2f}")
        if stop_price is not None:
            plan_bits.append(f"SL ${float(stop_price):,.2f}")
        if plan_bits:
            note_text = f"{note_text} | Exit plan: {' / '.join(plan_bits)} (then trail / VWAP gate)"
        with transaction.atomic():
            Trade.objects.create(
                bot_config=bot_config,
                symbol=bot_config.symbol,
                status='OPEN',
                side=side,
                entry_time=candle_time,
                entry_price=price,
                quantity=quantity,
                cost=spend,
                stop_price=stop_price,
                target_price=target_price,
                notes=note_text,
            )
            bot_config.current_cash -= spend
            bot_config.save(update_fields=['current_cash', 'updated_at'])

        return True, (
            f"Executed {bot_config.mode} {side} OPEN: {quantity:.6f} {bot_config.symbol} "
            f"@ ${price:,.2f} (Cost: ${spend:,.2f})"
            + (f" | {mirror_error}" if mirror_error else "")
        )

    @staticmethod
    def _close_position(
        bot_config: BotConfig,
        open_trade: Trade,
        binance: Optional[BinanceService],
        candle_time,
        price: Decimal,
        mirror: bool = False,
        execute_live: bool = False,
        reason: str = "",
    ) -> tuple[bool, str]:
        is_live = bot_config.mode == "LIVE"
        fee_pct = bot_config.fee_pct
        qty = open_trade.quantity
        entry_price = open_trade.entry_price
        cost = open_trade.cost
        is_long = open_trade.side == "LONG"

        exit_price = price
        binance_order_id = None
        demo_order_id = None
        live_order_id = None
        mirror_error = ""

        if is_live:
            if binance is None:
                binance = BinanceService.for_bot(bot_config)
            if not binance.is_authenticated:
                return False, "SELL signal failed: Bot mode is LIVE but BINANCE_API_KEY/SECRET are missing."

            close_side = Client.SIDE_SELL if is_long else Client.SIDE_BUY
            close_qty = binance.round_quantity(bot_config.symbol, qty)
            res = binance.place_market_order(
                bot_config.symbol, close_side, close_qty, reduce_only=True
            )
            binance_order_id = res.get("orderId")
            if res.get("executedQty") and float(res["executedQty"]) > 0:
                qty = Decimal(str(res["executedQty"]))
            if res.get("cummulativeQuoteQty") and float(res["cummulativeQuoteQty"]) > 0:
                quote_qty = Decimal(str(res["cummulativeQuoteQty"]))
                exit_price = quote_qty / qty if qty else exit_price

        close_side = Client.SIDE_SELL if is_long else Client.SIDE_BUY
        demo_client = binance if (binance is not None and binance.is_authenticated and binance.is_demo) else ExecutionService._env_client(bot_config, "DEMO")
        if (
            mirror
            and ExecutionService._is_demo_mirrored(open_trade)
            and demo_client is not None
        ):
            close_qty = demo_client.round_quantity(bot_config.symbol, qty)
            if close_qty <= 0:
                mirror_error = f"Demo mirror skipped: rounded quantity is 0 for {bot_config.symbol}."
            else:
                try:
                    res = demo_client.place_market_order(
                        bot_config.symbol, close_side, close_qty, reduce_only=True
                    )
                    demo_order_id = res.get("orderId")
                except Exception as exc:
                    logger.exception("Failed to mirror %s close to demo", bot_config.symbol)
                    mirror_error = f"Demo mirror failed: {exc}"

        if execute_live and not is_live and "Binance #" in (open_trade.notes or ""):
            live_client = ExecutionService._env_client(bot_config, "LIVE")
            if live_client is not None:
                try:
                    close_qty = live_client.round_quantity(bot_config.symbol, qty)
                    if close_qty <= 0:
                        mirror_error = _append_error(mirror_error, "Live close skipped: rounded quantity is 0.")
                    else:
                        res = live_client.place_market_order(
                            bot_config.symbol, close_side, close_qty, reduce_only=True
                        )
                        live_order_id = res.get("orderId")
                except Exception as exc:
                    logger.exception("Failed to mirror %s close to live", bot_config.symbol)
                    mirror_error = _append_error(mirror_error, f"Live close failed: {exc}")

        entry_fee = cost * fee_pct
        exit_fee = qty * exit_price * fee_pct
        if is_long:
            net_revenue = qty * exit_price - exit_fee
            pnl = net_revenue - cost
        else:
            pnl = (entry_price - exit_price) * qty - entry_fee - exit_fee
            net_revenue = cost + pnl

        pnl_pct = (pnl / cost) * Decimal("100.0") if cost else Decimal("0.00")
        tags: list[str] = []
        if binance_order_id:
            tags.append(f"Binance #{binance_order_id}")
        if demo_order_id:
            tags.append(f"Demo #{demo_order_id}")
        if live_order_id:
            tags.append(f"Binance #{live_order_id}")
        if binance_order_id:
            mode_tag = " | ".join(tags)
        elif tags:
            mode_tag = "Paper | " + " | ".join(tags)
        else:
            mode_tag = "Paper"

        strat_lbl = ExecutionService._strategy_label(bot_config)
        outcome_tag = "WIN" if pnl > 0 else "LOSS"
        reason_bit = f" | {reason}" if reason else ""
        with transaction.atomic():
            open_trade.status = 'CLOSED'
            open_trade.exit_time = candle_time
            open_trade.exit_price = exit_price
            open_trade.net_revenue = net_revenue
            open_trade.pnl = pnl
            open_trade.pnl_pct = pnl_pct
            open_trade.is_win = pnl > 0
            close_note = (
                f"[{outcome_tag} | ${pnl:+,.2f}] Auto {open_trade.side} CLOSE "
                f"({mode_tag} @ ${exit_price:,.2f}) [{strat_lbl}]{reason_bit}"
            )
            open_trade.notes = f"{open_trade.notes}\n{close_note}" if open_trade.notes else close_note
            open_trade.save()

            bot_config.current_cash += net_revenue
            bot_config.save(update_fields=['current_cash', 'updated_at'])

        return True, (
            f"Executed {bot_config.mode} {open_trade.side} CLOSE @ ${exit_price:,.2f} | "
            f"Net PnL: ${pnl:+,.2f} ({pnl_pct:+.2f}%)"
            + (f" | {mirror_error}" if mirror_error else "")
        )

    @classmethod
    def process_signal(
        cls,
        bot_config: BotConfig,
        signal_data: dict,
        binance: Optional[BinanceService] = None,
    ) -> dict:
        signal_type = signal_data.get("signal", "NONE")
        price_raw = signal_data.get("price", signal_data.get("active_price"))
        if "timestamp" not in signal_data or price_raw is None:
            reason = signal_data.get("reason", "Insufficient candle data to evaluate EMA crossover.")
            return {
                "signal": signal_type,
                "executed": False,
                "message": reason,
                "price": signal_data.get("active_price", 0.0),
                "current_cash": float(bot_config.current_cash),
            }

        candle_time = signal_data["timestamp"]
        if isinstance(candle_time, str):
            candle_time = datetime.fromisoformat(candle_time.replace("Z", "+00:00"))
        price = Decimal(str(price_raw))
        fast_ema_raw = signal_data.get("fast_ema")
        slow_ema_raw = signal_data.get("slow_ema")
        fast_ema = Decimal(str(fast_ema_raw)) if fast_ema_raw is not None else None
        slow_ema = Decimal(str(slow_ema_raw)) if slow_ema_raw is not None else None
        details = signal_data.get("details") or {}
        vol_stop_distance = signal_data.get("vol_stop_distance")
        if vol_stop_distance is None:
            vol_stop_distance = details.get("vol_stop_distance")
        target_distance = signal_data.get("target_distance")
        fee_pct = bot_config.fee_pct

        is_live = bot_config.mode == "LIVE"
        is_demo_mode = bot_config.mode == "DEMO"
        execute_live = bool(getattr(bot_config, "execute_live", False))
        account = getattr(bot_config, "account", None)
        if (is_live or is_demo_mode) and binance is None:
            binance = BinanceService.for_bot(bot_config)

        demo_requested = is_demo_mode or bool(getattr(bot_config, "mirror_to_demo", False))
        if account is not None:
            has_demo_creds = account.has_demo_credentials
        else:
            has_demo_creds = bool(
                binance is not None
                and getattr(binance, "is_authenticated", False)
                and getattr(binance, "is_demo", False)
            )
        # Demo mirroring is independent of the Live layer: a bot can run paper,
        # demo and live together when both boxes are ticked.
        mirror = bool(demo_requested and has_demo_creds)

        # If the bot was switched to LIVE with a paper position still open, mirror
        # it onto Binance now so the local and exchange state stay in sync. PAPER
        # bots mirror any existing paper position to the demo account instead.
        sync_message = ""
        if is_live:
            synced, sync_message = cls.sync_open_position_to_binance(
                bot_config, binance=binance, price=price
            )
            if not synced:
                logger.error(sync_message)
                return {
                    "signal": signal_type,
                    "executed": False,
                    "message": sync_message,
                    "price": float(price),
                    "current_cash": float(bot_config.current_cash),
                }
        elif mirror:
            synced, sync_message = cls.sync_open_position_to_demo(
                bot_config, binance=binance, price=price
            )
            if not synced:
                logger.warning(sync_message)

        # Deduplicate repeated polls on the exact same closed candle; exits (BUYCLOSE/SELLCLOSE)
        # must never be blocked by an earlier HOLD/NONE log while an open position still exists.
        is_close_signal = signal_type in ("BUYCLOSE", "SELLCLOSE")
        is_intrabar_exit = bool(signal_data.get("is_intrabar_exit")) or is_close_signal
        has_matching_open = False
        if is_close_signal:
            expected_close_side = "LONG" if signal_type == "BUYCLOSE" else "SHORT"
            has_matching_open = Trade.objects.filter(
                bot_config=bot_config, status="OPEN", side=expected_close_side
            ).exists()
        already_logged = (
            False
            if (is_close_signal and has_matching_open)
            else (
                SignalLog.objects.filter(bot_config=bot_config, timestamp=candle_time, signal_type=signal_type).exists()
                if is_intrabar_exit
                else SignalLog.objects.filter(bot_config=bot_config, timestamp=candle_time).exists()
            )
        )
        if already_logged:
            duplicate_message = (
                f"Candle {candle_time.strftime('%Y-%m-%d %H:%M UTC')} already evaluated; "
                "waiting for next close."
            )
            return {
                "signal": signal_type,
                "executed": False,
                "duplicate": True,
                "message": " | ".join(m for m in (sync_message, duplicate_message) if m),
                "price": float(price),
                "current_cash": float(bot_config.current_cash),
            }

        open_trade = Trade.objects.filter(bot_config=bot_config, status='OPEN').first()

        if open_trade is not None and signal_data.get("trailing_note"):
            cls._apply_trailing_note(open_trade, signal_data.get("trailing_note", ""))

        executed = False
        messages = [sync_message] if sync_message else []
        signal_reason = signal_data.get("reason")

        if signal_type in ("BUYCLOSE", "SELLCLOSE"):
            if signal_reason:
                messages.append(signal_reason)
            expected_side = "LONG" if signal_type == "BUYCLOSE" else "SHORT"
            if open_trade is not None and open_trade.side == expected_side:
                if open_trade.entry_time is not None and open_trade.entry_time == candle_time:
                    messages.append(
                        f"{signal_type} ignored: {expected_side} was opened on this same candle; "
                        "waiting for the next closed candle."
                    )
                else:
                    closed, close_msg = cls._close_position(
                        bot_config, open_trade, binance, candle_time, price, mirror=mirror,
                        execute_live=execute_live, reason=signal_reason or "",
                    )
                    messages.append(close_msg)
                    executed = closed
            else:
                messages.append(f"{signal_type} ignored: No open {expected_side} position.")
        elif signal_type in ("BUY", "SELL"):
            if signal_reason:
                messages.append(signal_reason)
            target_side = "LONG" if signal_type == "BUY" else "SHORT"

            if open_trade is not None and open_trade.side == target_side:
                messages.append(
                    f"{signal_type} signal ignored: Already holding an open {target_side} "
                    f"position from {open_trade.entry_time}."
                )
            else:
                if open_trade is not None:
                    closed, close_msg = cls._close_position(
                        bot_config, open_trade, binance, candle_time, price, mirror=mirror,
                        execute_live=execute_live,
                        reason=f"Reversal to {target_side}",
                    )
                    messages.append(close_msg)
                    executed = closed
                    if not closed:
                        messages.append(f"{signal_type} aborted: Could not close existing {open_trade.side}.")
                        target_side = None

                if target_side is not None:
                    fixed_qty = getattr(bot_config, "order_qty", None)
                    if fixed_qty is not None and fixed_qty > 0:
                        raw_qty = fixed_qty
                        notional = raw_qty * price
                        fee = notional * fee_pct
                        spend = notional + fee
                        if spend > bot_config.current_cash:
                            messages.append(
                                f"{signal_type} signal ignored: Order cost (${spend:.2f} for {raw_qty} {bot_config.symbol}) "
                                f"exceeds available cash (${bot_config.current_cash:.2f})"
                            )
                        elif is_live and not binance.is_authenticated:
                            messages.append(
                                f"{signal_type} signal failed: Bot mode is LIVE but BINANCE_API_KEY/SECRET are missing."
                            )
                        else:
                            opened, open_msg = cls._open_position(
                                bot_config, binance, target_side, price, raw_qty, spend, candle_time,
                                mirror=mirror, reason=signal_reason or "", execute_live=execute_live,
                                stop_distance=vol_stop_distance,
                                target_distance=target_distance,
                            )
                            messages.append(open_msg)
                            executed = executed or opened
                    else:
                        spend = (
                            min(bot_config.order_amount_usdt, bot_config.current_cash)
                            if bot_config.order_amount_usdt > 0
                            else bot_config.current_cash
                        )
                        if spend < Decimal("10.00"):
                            messages.append(
                                f"{signal_type} signal ignored: Order size (${spend:.2f}) is below minimum "
                                f"$10.00 USDT (Available cash: ${bot_config.current_cash:.2f})"
                            )
                        elif is_live and not binance.is_authenticated:
                            messages.append(
                                f"{signal_type} signal failed: Bot mode is LIVE but BINANCE_API_KEY/SECRET are missing."
                            )
                        else:
                            fee = spend * fee_pct
                            investable = spend - fee
                            raw_qty = investable / price
                            opened, open_msg = cls._open_position(
                                bot_config, binance, target_side, price, raw_qty, spend, candle_time,
                                mirror=mirror, reason=signal_reason or "", execute_live=execute_live,
                                stop_distance=vol_stop_distance,
                                target_distance=target_distance,
                            )
                            messages.append(open_msg)
                            executed = executed or opened
        else:
            messages.append(signal_reason or "No signal on latest candle. Holding state.")

        strat_lbl = cls._strategy_label(bot_config)
        raw_msg = " | ".join(m for m in messages if m)
        tag = f"{strat_lbl} · {cls._CODE_VERSION}"
        message = f"[{tag}] {raw_msg}" if raw_msg else f"[{tag}]"

        # Record into SignalLog
        SignalLog.objects.create(
            bot_config=bot_config,
            timestamp=candle_time,
            symbol=bot_config.symbol,
            signal_type=signal_type,
            price=price,
            fast_ema=fast_ema,
            slow_ema=slow_ema,
            details=details,
            executed=executed,
            message=message,
        )

        return {
            "signal": signal_type,
            "executed": executed,
            "message": message,
            "price": float(price),
            "current_cash": float(bot_config.current_cash),
        }
