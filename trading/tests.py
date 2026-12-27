import json
from datetime import datetime, timezone as dt_tz
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pandas as pd
import numpy as np
from django.contrib.auth import get_user_model
from django.test import Client as DjangoClient, TestCase
from django.urls import reverse

from trading.models import DEFAULT_BOT_SYMBOLS, AIAnalysisLog, BotConfig, SignalLog, Trade, TradingAccount, WatchlistItem
from trading.services.execution_service import ExecutionService
from trading.tasks import run_all_active_bots


class ExecutionServiceTests(TestCase):
    def setUp(self):
        self.bot = BotConfig.objects.create(
            name="Test EMA Bot",
            symbol="BTCUSDT",
            interval="15m",
            fast_ema_period=20,
            slow_ema_period=50,
            initial_capital=Decimal("1000.00"),
            current_cash=Decimal("1000.00"),
            order_amount_usdt=Decimal("50.00"),
            fee_pct=Decimal("0.0010"),
            mode="PAPER",
            is_active=True,
        )

    def test_insufficient_data_does_not_crash(self):
        res = ExecutionService.process_signal(
            self.bot,
            {"signal": "NONE", "reason": "Insufficient data"},
        )
        self.assertFalse(res["executed"])
        self.assertEqual(res["message"], "Insufficient data")
        self.assertEqual(SignalLog.objects.count(), 0)

    def test_fixed_order_size_paper_buy_sell_preserves_remaining_cash(self):
        t1 = datetime(2026, 11, 25, 10, 0, tzinfo=dt_tz.utc)
        buy_res = ExecutionService.process_signal(
            self.bot,
            {
                "signal": "BUY",
                "timestamp": t1,
                "price": 50000.0,
                "fast_ema": 50100.0,
                "slow_ema": 50000.0,
            },
        )
        self.assertTrue(buy_res["executed"])
        self.bot.refresh_from_db()
        # Only $50 deducted from $1000 -> $950 left
        self.assertEqual(self.bot.current_cash, Decimal("950.00"))
        trade = Trade.objects.get(bot_config=self.bot, status="OPEN")
        self.assertEqual(trade.cost, Decimal("50.0000"))

        # Same candle timestamp is deduplicated
        dup_res = ExecutionService.process_signal(
            self.bot,
            {
                "signal": "BUY",
                "timestamp": t1,
                "price": 50000.0,
                "fast_ema": 50100.0,
                "slow_ema": 50000.0,
            },
        )
        self.assertTrue(dup_res.get("duplicate"))
        self.assertEqual(SignalLog.objects.count(), 1)

        # Next candle SELL at higher price adds net_revenue back to $950
        t2 = datetime(2026, 11, 25, 10, 15, tzinfo=dt_tz.utc)
        sell_res = ExecutionService.process_signal(
            self.bot,
            {
                "signal": "SELL",
                "timestamp": t2,
                "price": 55000.0,
                "fast_ema": 54800.0,
                "slow_ema": 54900.0,
            },
        )
        self.assertTrue(sell_res["executed"])
        self.bot.refresh_from_db()
        trade.refresh_from_db()
        self.assertEqual(trade.status, "CLOSED")
        self.assertTrue(trade.is_win)
        # SELL reverses the position: long is closed and a new SHORT is opened
        short = Trade.objects.get(bot_config=self.bot, status="OPEN")
        self.assertEqual(short.side, "SHORT")
        self.assertGreater(self.bot.current_cash, Decimal("900.00"))

    def test_live_mode_executes_binance_orders_with_mock(self):
        self.bot.mode = "LIVE"
        self.bot.mirror_to_demo = False  # live-only: no demo mirror
        self.bot.save(update_fields=["mode", "mirror_to_demo"])

        mock_binance = MagicMock()
        mock_binance.is_authenticated = True
        mock_binance.round_quantity.side_effect = lambda sym, qty: Decimal("0.00100")
        mock_binance.place_market_order.side_effect = [
            {"orderId": 12345, "executedQty": "0.00100", "cummulativeQuoteQty": "50.00"},
            {"orderId": 12346, "executedQty": "0.00100", "cummulativeQuoteQty": "52.00"},
            {"orderId": 12347, "executedQty": "0.00100", "cummulativeQuoteQty": "52.00"},
        ]

        t1 = datetime(2026, 11, 25, 11, 0, tzinfo=dt_tz.utc)
        buy_res = ExecutionService.process_signal(
            self.bot,
            {"signal": "BUY", "timestamp": t1, "price": 50000.0, "fast_ema": 50100.0, "slow_ema": 50000.0},
            binance=mock_binance,
        )
        self.assertTrue(buy_res["executed"])
        trade = Trade.objects.get(bot_config=self.bot)
        self.assertIn("Binance #12345", trade.notes)

        t2 = datetime(2026, 11, 25, 11, 15, tzinfo=dt_tz.utc)
        sell_res = ExecutionService.process_signal(
            self.bot,
            {"signal": "SELL", "timestamp": t2, "price": 52000.0, "fast_ema": 51800.0, "slow_ema": 51900.0},
            binance=mock_binance,
        )
        self.assertTrue(sell_res["executed"])
        trade.refresh_from_db()
        self.assertEqual(trade.status, "CLOSED")
        self.assertEqual(trade.pnl, Decimal("1.9480"))
        self.assertIn("Binance #12346", trade.notes)
        short = Trade.objects.get(bot_config=self.bot, status="OPEN")
        self.assertEqual(short.side, "SHORT")

    def test_paper_mode_mirrors_signals_to_demo_account(self):
        self.assertTrue(self.bot.mirror_to_demo)

        mock_binance = MagicMock()
        mock_binance.is_authenticated = True
        mock_binance.is_demo = True
        mock_binance.round_quantity.side_effect = lambda sym, qty: Decimal("0.00100")
        mock_binance.place_market_order.side_effect = [
            {"orderId": 900, "executedQty": "0.00100", "cummulativeQuoteQty": "50.00"},
            {"orderId": 901, "executedQty": "0.00100", "cummulativeQuoteQty": "52.00"},
            {"orderId": 902, "executedQty": "0.00100", "cummulativeQuoteQty": "52.00"},
        ]

        t1 = datetime(2026, 11, 25, 14, 0, tzinfo=dt_tz.utc)
        buy_res = ExecutionService.process_signal(
            self.bot,
            {"signal": "BUY", "timestamp": t1, "price": 50000.0, "fast_ema": 50100.0, "slow_ema": 50000.0},
            binance=mock_binance,
        )
        self.assertTrue(buy_res["executed"])
        trade = Trade.objects.get(bot_config=self.bot, status="OPEN")
        self.assertIn("Demo #900", trade.notes)
        self.bot.refresh_from_db()
        self.assertEqual(self.bot.current_cash, Decimal("950.00"))
        self.assertEqual(trade.cost, Decimal("50.0000"))

        t2 = datetime(2026, 11, 25, 14, 15, tzinfo=dt_tz.utc)
        sell_res = ExecutionService.process_signal(
            self.bot,
            {"signal": "SELL", "timestamp": t2, "price": 52000.0, "fast_ema": 51800.0, "slow_ema": 51900.0},
            binance=mock_binance,
        )
        self.assertTrue(sell_res["executed"])
        trade.refresh_from_db()
        self.assertEqual(trade.status, "CLOSED")
        self.assertIn("Demo #901", trade.notes)
        short = Trade.objects.get(bot_config=self.bot, status="OPEN")
        self.assertEqual(short.side, "SHORT")
        self.assertIn("Demo #902", short.notes)
        self.assertEqual(mock_binance.place_market_order.call_count, 3)

    def test_demo_mode_falls_back_to_paper_when_demo_order_fails(self):
        account = TradingAccount.objects.create(
            name="Demo Abort Acct", environment="DEMO", market="futures", demo_api_key="demo-key",
        )
        account.set_demo_api_secret("demo-secret")
        account.save()
        self.bot.account = account
        self.bot.mode = "DEMO"
        self.bot.mirror_to_demo = True
        self.bot.save(update_fields=["account", "mode", "mirror_to_demo"])

        mock_binance = MagicMock()
        mock_binance.is_authenticated = True
        mock_binance.is_demo = True
        mock_binance.round_quantity.side_effect = lambda sym, qty: Decimal("0.00100")
        mock_binance.validate_futures_order.return_value = (True, "")
        mock_binance.place_market_order.side_effect = Exception("APIError(code=-1121): Invalid symbol.")

        t1 = datetime(2026, 11, 25, 14, 30, tzinfo=dt_tz.utc)
        res = ExecutionService.process_signal(
            self.bot,
            {"signal": "BUY", "timestamp": t1, "price": 50000.0, "fast_ema": 50100.0, "slow_ema": 50000.0},
            binance=mock_binance,
        )
        # An unsupported demo symbol must still be tradable on paper for validation.
        self.assertTrue(res["executed"])
        trade = Trade.objects.get(bot_config=self.bot, status="OPEN")
        self.assertNotIn("Demo #", trade.notes)
        self.assertIn("Demo mirror failed", res["message"])
        self.bot.refresh_from_db()
        self.assertEqual(self.bot.current_cash, Decimal("950.00"))

    def test_paper_mode_does_not_mirror_to_mainnet(self):
        mock_binance = MagicMock()
        mock_binance.is_authenticated = True
        mock_binance.is_demo = False

        t1 = datetime(2026, 11, 25, 15, 0, tzinfo=dt_tz.utc)
        res = ExecutionService.process_signal(
            self.bot,
            {"signal": "BUY", "timestamp": t1, "price": 50000.0, "fast_ema": 50100.0, "slow_ema": 50000.0},
            binance=mock_binance,
        )
        self.assertTrue(res["executed"])
        self.assertEqual(mock_binance.place_market_order.call_count, 0)
        trade = Trade.objects.get(bot_config=self.bot, status="OPEN")
        self.assertIn("(Paper)", trade.notes)

    def test_switching_to_live_syncs_open_paper_position_to_binance(self):
        t1 = datetime(2026, 11, 25, 13, 0, tzinfo=dt_tz.utc)
        buy_res = ExecutionService.process_signal(
            self.bot,
            {"signal": "BUY", "timestamp": t1, "price": 50000.0, "fast_ema": 50100.0, "slow_ema": 50000.0},
        )
        self.assertTrue(buy_res["executed"])
        trade = Trade.objects.get(bot_config=self.bot, status="OPEN")
        self.assertIn("(Paper)", trade.notes)
        self.bot.refresh_from_db()
        self.assertEqual(self.bot.current_cash, Decimal("950.00"))

        self.bot.mode = "LIVE"
        self.bot.save(update_fields=["mode"])

        mock_binance = MagicMock()
        mock_binance.is_authenticated = True
        mock_binance.round_quantity.side_effect = lambda sym, qty: Decimal("0.00100")
        mock_binance.place_market_order.return_value = {
            "orderId": 555,
            "executedQty": "0.00100",
            "cummulativeQuoteQty": "49.50",
        }

        t2 = datetime(2026, 11, 25, 13, 15, tzinfo=dt_tz.utc)
        res = ExecutionService.process_signal(
            self.bot,
            {"signal": "NONE", "timestamp": t2, "price": 49500.0, "fast_ema": 49400.0, "slow_ema": 49500.0},
            binance=mock_binance,
        )
        self.assertFalse(res["executed"])

        self.assertEqual(mock_binance.place_market_order.call_count, 1)
        self.assertEqual(mock_binance.place_market_order.call_args.args[1], "BUY")

        trade.refresh_from_db()
        self.bot.refresh_from_db()
        self.assertIn("Binance #555", trade.notes)
        self.assertEqual(trade.quantity, Decimal("0.00100000"))
        self.assertEqual(trade.cost, Decimal("49.5000"))
        self.assertEqual(trade.entry_price, Decimal("49500.0000"))
        self.assertEqual(self.bot.current_cash, Decimal("950.50"))

        # Polling the same candle again must not place a second sync order.
        dup_res = ExecutionService.process_signal(
            self.bot,
            {"signal": "NONE", "timestamp": t2, "price": 49500.0, "fast_ema": 49400.0, "slow_ema": 49500.0},
            binance=mock_binance,
        )
        self.assertTrue(dup_res.get("duplicate"))
        self.assertEqual(mock_binance.place_market_order.call_count, 1)

    def test_paper_short_profit_on_price_drop(self):
        t1 = datetime(2026, 11, 25, 12, 0, tzinfo=dt_tz.utc)
        sell_res = ExecutionService.process_signal(
            self.bot,
            {"signal": "SELL", "timestamp": t1, "price": 50000.0, "fast_ema": 49900.0, "slow_ema": 50000.0},
        )
        self.assertTrue(sell_res["executed"])
        short = Trade.objects.get(bot_config=self.bot, status="OPEN")
        self.assertEqual(short.side, "SHORT")

        t2 = datetime(2026, 11, 25, 12, 15, tzinfo=dt_tz.utc)
        buy_res = ExecutionService.process_signal(
            self.bot,
            {"signal": "BUY", "timestamp": t2, "price": 45000.0, "fast_ema": 45100.0, "slow_ema": 45000.0},
        )
        self.assertTrue(buy_res["executed"])
        short.refresh_from_db()
        self.assertEqual(short.status, "CLOSED")
        self.assertTrue(short.is_win)
        self.assertGreater(short.pnl, Decimal("0"))
        # BUY reversed the short into a fresh LONG
        long_trade = Trade.objects.get(bot_config=self.bot, status="OPEN")
        self.assertEqual(long_trade.side, "LONG")

    @patch("trading.services.execution_service.BinanceService")
    def test_reconcile_synced_position_deducts_cost_from_cash(self, mock_bs_cls):
        account = TradingAccount.objects.create(
            name="Sync Cash Test",
            environment="DEMO",
            market="futures",
            demo_api_key="demo-key",
        )
        account.set_demo_api_secret("demo-secret")
        account.save()
        bot = BotConfig.objects.create(
            account=account,
            name="Sync TSLA Bot",
            symbol="TSLAUSDT",
            interval="5m",
            strategy_type="stddev",
            strategy_params={},
            mode="DEMO",
            mirror_to_demo=True,
            initial_capital=Decimal("1000.00"),
            current_cash=Decimal("1000.00"),
            order_qty=Decimal("1.000000"),
            fee_pct=Decimal("0.0005"),
            is_active=True,
        )
        inst = mock_bs_cls.from_account.return_value
        inst.is_authenticated = True
        inst.market = "futures"
        inst.portfolio_margin = False
        inst.client.futures_position_information.return_value = [
            {"symbol": "TSLAUSDT", "positionAmt": "1", "entryPrice": "100", "markPrice": "100"}
        ]

        res = ExecutionService.reconcile_account_positions(account)
        self.assertTrue(res["ok"])
        bot.refresh_from_db()
        trade = Trade.objects.get(bot_config=bot, status="OPEN")
        expected_cost = Decimal("1") * Decimal("100") * (Decimal("1") + bot.fee_pct)
        self.assertEqual(trade.side, "LONG")
        self.assertAlmostEqual(float(trade.cost), float(expected_cost), places=4)
        self.assertAlmostEqual(float(bot.current_cash), float(Decimal("1000") - expected_cost), places=4)

    @patch("trading.services.execution_service.BinanceService")
    def test_sync_task_keeps_paper_only_trade_but_closes_mirrored_gone(self, mock_bs_cls):
        from trading.tasks import sync_account_positions_task

        account = TradingAccount.objects.create(
            name="Phantom Acct", environment="DEMO", market="futures", demo_api_key="demo-key",
        )
        account.set_demo_api_secret("demo-secret")
        account.save()
        paper_bot = BotConfig.objects.create(
            account=account, name="CLUSDT Bot", symbol="CLUSDT", interval="5m",
            mode="DEMO", mirror_to_demo=True,
            initial_capital=Decimal("1000.00"), current_cash=Decimal("900.00"),
            is_active=True,
        )
        mirrored_bot = BotConfig.objects.create(
            account=account, name="BTC Bot", symbol="BTCUSDT", interval="5m",
            mode="DEMO", mirror_to_demo=True,
            initial_capital=Decimal("1000.00"), current_cash=Decimal("900.00"),
            is_active=True,
        )
        Trade.objects.create(
            bot_config=paper_bot, symbol="CLUSDT", status="OPEN", side="SHORT",
            entry_time=datetime(2026, 12, 23, 7, 5, tzinfo=dt_tz.utc),
            entry_price=Decimal("83.40"), quantity=Decimal("1.000000"),
            cost=Decimal("83.44"), notes="Auto SHORT BUY (Paper)",
        )
        Trade.objects.create(
            bot_config=mirrored_bot, symbol="BTCUSDT", status="OPEN", side="SHORT",
            entry_time=datetime(2026, 12, 23, 7, 5, tzinfo=dt_tz.utc),
            entry_price=Decimal("47000"), quantity=Decimal("0.010000"),
            cost=Decimal("470.00"), notes="Auto SHORT BUY (Paper | Demo #123)",
        )

        inst = mock_bs_cls.from_account.return_value
        inst.is_authenticated = True
        inst.market = "futures"
        inst.portfolio_margin = False
        inst.client.futures_position_information.return_value = []  # nothing on demo
        inst.get_live_price.return_value = None

        res = sync_account_positions_task()
        self.assertIn(account.id, res["accounts"])
        # Paper-only instrument stays open for paper validation.
        self.assertEqual(Trade.objects.filter(bot_config=paper_bot, status="OPEN").count(), 1)
        # A trade that WAS mirrored but vanished on demo gets closed.
        self.assertEqual(Trade.objects.filter(bot_config=mirrored_bot, status="OPEN").count(), 0)


class DashboardViewsTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser("superadmin", "admin@test.local", "pass1234")
        self.client = DjangoClient()
        self.client.force_login(self.admin)
        self.bot = BotConfig.objects.create(
            name="Dashboard Bot",
            symbol="BTCUSDT",
            interval="15m",
            fast_ema_period=20,
            slow_ema_period=50,
            order_amount_usdt=Decimal("50.00"),
            mode="PAPER",
            is_active=True,
        )

    def test_dashboard_renders(self):
        resp = self.client.get(reverse("trading:dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "EMA Pullback")
        self.assertContains(resp, "VWAP Spread")
        self.assertContains(resp, "StdDev Regression")

    def test_update_and_toggle_bot_endpoints(self):
        url = reverse("trading:update_bot", args=[self.bot.id])
        resp = self.client.post(
            url,
            data=json.dumps({
                "symbol": "ethusdt",
                "interval": "5m",
                "fast_ema_period": 10,
                "slow_ema_period": 30,
                "order_amount_usdt": 125,
                "mode": "LIVE",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.bot.refresh_from_db()
        self.assertEqual(self.bot.symbol, "ETHUSDT")
        self.assertEqual(self.bot.interval, "5m")
        self.assertEqual(self.bot.order_amount_usdt, Decimal("125.00"))
        self.assertEqual(self.bot.mode, "LIVE")

        # Reject invalid order size < $10
        bad = self.client.post(
            url,
            data=json.dumps({"order_amount_usdt": 5}),
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)

        # Toggle active flag
        tresp = self.client.post(reverse("trading:toggle_bot", args=[self.bot.id]))
        self.assertEqual(tresp.status_code, 200)
        self.bot.refresh_from_db()
        self.assertFalse(self.bot.is_active)

    @patch("trading.views.BinanceService")
    def test_api_status_returns_chart_and_kpis(self, mock_bs_cls):
        idx = pd.date_range("2026-11-25", periods=5, freq="15min", tz="UTC")
        df = pd.DataFrame(
            {
                "open": [100.0, 101.0, 102.0, 103.0, 104.0],
                "high": [102.0, 103.0, 104.0, 105.0, 106.0],
                "low": [99.0, 100.0, 101.0, 102.0, 103.0],
                "close": [101.0, 102.0, 103.0, 104.0, 105.0],
                "volume": [10.0, 10.0, 10.0, 10.0, 10.0],
            },
            index=idx,
        )
        inst = mock_bs_cls.return_value
        mock_bs_cls.for_bot.return_value = inst
        inst.is_authenticated = True
        inst.is_demo = True
        inst.demo = False
        inst.testnet = True
        inst.market = "futures"
        inst.get_ticker_price.return_value = 105.0
        inst.get_account_balances.return_value = {"usdt": 5000.0, "asset": 0.1}
        inst.fetch_klines.return_value = df

        resp = self.client.get(reverse("trading:api_status"))
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["kpis"]["active_bots"], 1)
        self.assertEqual(payload["kpis"]["total_bots"], 1)
        self.assertEqual(payload["bots"][0]["order_amount_usdt"], 50.0)
        self.assertEqual(len(payload["chart"]["timestamps"]), 5)

    @patch("trading.views.BinanceService")
    def test_api_status_exposes_renko_brick_size(self, mock_bs_cls):
        idx = pd.date_range("2026-11-25", periods=5, freq="5min", tz="UTC")
        df = pd.DataFrame(
            {
                "open": [100.0, 101.0, 102.0, 103.0, 104.0],
                "high": [102.0, 103.0, 104.0, 105.0, 106.0],
                "low": [99.0, 100.0, 101.0, 102.0, 103.0],
                "close": [101.0, 102.0, 103.0, 104.0, 105.0],
                "volume": [10.0, 10.0, 10.0, 10.0, 10.0],
            },
            index=idx,
        )
        inst = mock_bs_cls.return_value
        mock_bs_cls.for_bot.return_value = inst
        inst.is_authenticated = True
        inst.is_demo = True
        inst.demo = False
        inst.testnet = True
        inst.market = "futures"
        inst.get_ticker_price.return_value = 105.0
        inst.get_account_balances.return_value = {"usdt": 5000.0, "asset": 0.1}
        inst.fetch_klines.return_value = df

        renko = BotConfig.objects.create(
            name="Renko Brick Bot", symbol="ETHUSDT", interval="5m",
            strategy_type="renko", strategy_params={"brick_multiplier": 2.5},
            mode="PAPER", is_active=True,
        )
        SignalLog.objects.create(
            bot_config=renko,
            timestamp=datetime(2026, 11, 25, 10, 0, tzinfo=dt_tz.utc),
            symbol="ETHUSDT", signal_type="HOLD", price=Decimal("100.0"),
            executed=False, details={"renko_brick_size": 1.25}, message="hold",
        )

        resp = self.client.get(reverse("trading:api_status") + "?chart=0")
        self.assertEqual(resp.status_code, 200)
        row = next(b for b in resp.json()["bots"] if b["id"] == renko.id)
        self.assertAlmostEqual(row["brick_size"], 1.25)


class BotTasksAndCountTests(TestCase):
    def test_paused_bot_does_not_spawn_duplicate_default_bot(self):
        paused_bot = BotConfig.objects.create(
            name="Paused Bot",
            symbol="BTCUSDT",
            interval="15m",
            is_active=False,
        )
        results = run_all_active_bots()
        self.assertEqual(results, [])
        self.assertEqual(BotConfig.objects.count(), 1)
        self.assertEqual(BotConfig.objects.first().id, paused_bot.id)

    @patch("trading.tasks.run_trading_cycle_for_bot")
    def test_creates_default_bot_only_when_no_bots_exist(self, mock_run_cycle):
        mock_run_cycle.return_value = {"bot": "BTCUSDT Default EMA Bot", "signal": "NONE", "message": "ok"}
        self.assertEqual(BotConfig.objects.count(), 0)
        results = run_all_active_bots()
        self.assertEqual(BotConfig.objects.count(), 1)
        self.assertEqual(len(results), 1)
        mock_run_cycle.assert_called_once()

    @patch("trading.views.BinanceService")
    def test_dashboard_and_kpis_report_active_and_total_bots(self, mock_bs_cls):
        BotConfig.objects.create(name="Bot Active", symbol="BTCUSDT", is_active=True)
        BotConfig.objects.create(name="Bot Paused", symbol="ETHUSDT", is_active=False)

        inst = mock_bs_cls.return_value
        mock_bs_cls.for_bot.return_value = inst
        inst.is_authenticated = False
        inst.is_demo = False
        inst.demo = False
        inst.testnet = False
        inst.market = "futures"
        inst.get_ticker_price.return_value = 50000.0
        inst.get_account_balances.return_value = {"usdt": None, "asset": None}

        User = get_user_model()
        admin = User.objects.create_superuser("superadmin2", "admin2@test.local", "pass1234")
        client = DjangoClient()
        client.force_login(admin)
        dash_resp = client.get(reverse("trading:dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, "EMA Pullback")

        strat_resp = client.get(reverse("trading:strategy_detail", args=["ema"]))
        self.assertEqual(strat_resp.status_code, 200)
        self.assertContains(strat_resp, "1. BUY (Open LONG)")

        status_resp = client.get(reverse("trading:api_status") + "?chart=0")
        self.assertEqual(status_resp.status_code, 200)
        kpis = status_resp.json()["kpis"]
        self.assertEqual(kpis["active_bots"], 1)
        self.assertEqual(kpis["total_bots"], 2)



class MultiAccountSuperAdminTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser("superadmin3", "admin3@test.local", "pass1234")
        self.client = DjangoClient()

    def test_public_pages(self):
        for name in ("dashboard", "accounts", "accounts_compare", "binance_setup"):
            resp = self.client.get(reverse(f"trading:{name}"))
            self.assertEqual(resp.status_code, 200, name)

        api_resp = self.client.get(reverse("trading:api_status"))
        self.assertEqual(api_resp.status_code, 200)

    def test_ajax_login_returns_json(self):
        url = reverse("trading:login") + "?ajax=1"
        ok = self.client.post(url, data={"username": "superadmin3", "password": "pass1234", "next": "/accounts/compare/"})
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["ok"])
        self.assertEqual(ok.json()["next"], "/accounts/compare/")

        bad_client = DjangoClient()
        bad = bad_client.post(url, data={"username": "superadmin3", "password": "wrong", "next": "/accounts/compare/"})
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(bad.json()["ok"])

    def test_account_secret_encryption_and_seed_6_symbols(self):
        acct = TradingAccount(name="nitin", environment="DEMO", market="futures", leverage=5, api_key="KEY1234567890")
        acct.set_api_secret("SECRET_ABC_XYZ")
        acct.save()

        acct.refresh_from_db()
        self.assertTrue(acct.api_secret_encrypted.startswith("enc:v1:"))
        self.assertNotIn("SECRET_ABC_XYZ", acct.api_secret_encrypted)
        self.assertEqual(acct.get_api_secret(), "SECRET_ABC_XYZ")
        self.assertEqual(acct.masked_api_key, "KEY1...7890")

        created = acct.ensure_default_bots()
        self.assertEqual(len(created), 6)
        self.assertEqual(
            set(acct.bots.values_list("symbol", flat=True)),
            set(DEFAULT_BOT_SYMBOLS),
        )
        # Idempotent on second call
        self.assertEqual(acct.ensure_default_bots(), [])

    @patch("trading.views.BinanceService")
    def test_superadmin_account_endpoints(self, mock_bs_cls):
        self.client.force_login(self.admin)
        mock_bs_cls.from_account.return_value.test_connection.return_value = (True, "Demo Futures connected", 5000.0)

        create_resp = self.client.post(
            reverse("trading:create_account"),
            data=json.dumps({
                "name": "amol",
                "environment": "DEMO",
                "market": "futures",
                "leverage": 5,
                "api_key": "AMOLKEY12345",
                "api_secret": "AMOLSECRET123",
                "seed_symbols": True,
            }),
            content_type="application/json",
        )
        self.assertEqual(create_resp.status_code, 200)
        payload = create_resp.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["created_symbols"]), 6)

        acct_id = payload["account"]["id"]
        test_resp = self.client.post(reverse("trading:test_account", args=[acct_id]))
        self.assertEqual(test_resp.status_code, 200)
        self.assertTrue(test_resp.json()["ok"])

        acct = TradingAccount.objects.get(id=acct_id)
        self.assertEqual(acct.last_health_status, "OK")

        # Update without changing secret preserves encrypted secret
        upd_resp = self.client.post(
            reverse("trading:update_account", args=[acct_id]),
            data=json.dumps({"name": "amol", "environment": "DEMO", "market": "futures", "leverage": 10}),
            content_type="application/json",
        )
        self.assertEqual(upd_resp.status_code, 200)
        acct.refresh_from_db()
        self.assertEqual(acct.leverage, 10)
        self.assertEqual(acct.get_api_secret(), "AMOLSECRET123")

        # Bulk pause bots on account
        pause_resp = self.client.post(
            reverse("trading:toggle_account_bots", args=[acct_id]),
            data=json.dumps({"action": "pause"}),
            content_type="application/json",
        )
        self.assertEqual(pause_resp.status_code, 200)
        self.assertEqual(acct.bots.filter(is_active=True).count(), 0)

    @patch("trading.tasks.BinanceService")
    def test_paused_account_bots_are_skipped_in_cycle(self, mock_bs_cls):
        acct1 = TradingAccount.objects.create(name="acct1", is_active=True)
        acct2 = TradingAccount.objects.create(name="acct2", is_active=False)
        BotConfig.objects.create(account=acct1, name="A1 BTC", symbol="BTCUSDT", is_active=True)
        BotConfig.objects.create(account=acct2, name="A2 BTC", symbol="BTCUSDT", is_active=True)

        idx = pd.date_range("2026-11-25", periods=60, freq="15min", tz="UTC")
        df = pd.DataFrame(
            {
                "open": [100.0] * 60,
                "high": [101.0] * 60,
                "low": [99.0] * 60,
                "close": [100.0 + i * 0.1 for i in range(60)],
                "volume": [10.0] * 60,
            },
            index=idx,
        )
        inst = mock_bs_cls.for_bot.return_value
        inst.demo = True
        inst.testnet = False
        inst.market = "futures"
        inst.is_authenticated = False
        inst.is_demo = True
        inst.fetch_klines.return_value = df

        results = run_all_active_bots()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["account"], "acct1")


class BinanceWebSocketCacheTests(TestCase):
    def setUp(self):
        from trading.services.binance_ws import ws_manager
        self.ws_manager = ws_manager
        self.ws_manager.clear()

    def tearDown(self):
        self.ws_manager.clear()

    @patch.dict("os.environ", {"BINANCE_USE_WEBSOCKET": "false"})
    @patch("trading.services.binance_service.Client")
    def test_ticker_and_klines_use_ws_cache_without_repeat_rest_calls(self, mock_client_cls):
        from trading.services.binance_service import BinanceService

        mock_client = mock_client_cls.return_value
        mock_client.futures_symbol_ticker.return_value = {"price": "95000.5"}
        mock_client.futures_klines.return_value = [
            [1700000000000, "94000", "95200", "93800", "95000", "12.5", 0, 0, 0, 0, 0, 0],
        ]

        svc = BinanceService(api_key="", api_secret="", demo=False, testnet=False, market="futures", allow_env_credentials=False)
        self.assertAlmostEqual(svc.get_ticker_price("BTCUSDT"), 95000.5)
        self.assertAlmostEqual(svc.get_ticker_price("BTCUSDT"), 95000.5)
        mock_client.futures_symbol_ticker.assert_called_once()

        # Simulate WebSocket miniTicker update
        env_key = (False, False, "futures")
        self.ws_manager._handle_market_message(env_key, {
            "stream": "btcusdt@miniTicker",
            "data": {"e": "24hrMiniTicker", "s": "BTCUSDT", "c": "95123.45"},
        })
        self.assertAlmostEqual(svc.get_ticker_price("BTCUSDT"), 95123.45)

        # Initial REST kline fetch, then served from WS cache
        df1 = svc.fetch_klines("BTCUSDT", interval="15m")
        self.assertEqual(len(df1), 1)
        mock_client.futures_klines.assert_called_once()

        # Simulate WebSocket kline update for a new candle
        self.ws_manager._handle_market_message(env_key, {
            "stream": "btcusdt@kline_15m",
            "data": {
                "e": "kline",
                "s": "BTCUSDT",
                "k": {"t": 1700000900000, "s": "BTCUSDT", "i": "15m", "o": "95000", "h": "95500", "l": "94900", "c": "95400", "v": "8.0"},
            },
        })
        df2 = svc.fetch_klines("BTCUSDT", interval="15m")
        self.assertEqual(len(df2), 2)
        self.assertAlmostEqual(df2["close"].iloc[-1], 95400.0)
        mock_client.futures_klines.assert_called_once()

    @patch.dict("os.environ", {"BINANCE_USE_WEBSOCKET": "false"})
    @patch("trading.services.binance_service.Client")
    def test_stale_local_kline_cache_is_refreshed(self, mock_client_cls):
        import time as _time

        from trading.services.binance_service import BinanceService

        mock_client = mock_client_cls.return_value
        mock_client.futures_klines.return_value = [
            [1700000000000, "94000", "95200", "93800", "95000", "12.5", 0, 0, 0, 0, 0, 0],
        ]

        svc = BinanceService(api_key="", api_secret="", demo=False, testnet=False, market="futures", allow_env_credentials=False)
        svc.fetch_klines("BTCUSDT", interval="15m")
        # Simulate a worker that seeded its local cache hours ago.
        key = ((False, False, "futures"), "BTCUSDT", "15m")
        self.ws_manager._klines_updated[key] = _time.monotonic() - 3600
        svc.fetch_klines("BTCUSDT", interval="15m")
        # An expired local cache must not be served forever (worker freeze bug).
        self.assertEqual(mock_client.futures_klines.call_count, 2)

    @patch.dict("os.environ", {"BINANCE_USE_WEBSOCKET": "false"})
    @patch("trading.services.binance_service.Client")
    def test_account_balances_cached_and_updated_by_user_ws(self, mock_client_cls):
        from trading.services.binance_service import BinanceService

        mock_client = mock_client_cls.return_value
        mock_client.futures_account_balance.return_value = [{"asset": "USDT", "availableBalance": "4000.0"}]
        mock_client.futures_position_information.return_value = [
            {"symbol": "BTCUSDT", "positionAmt": "0.05"},
            {"symbol": "ETHUSDT", "positionAmt": "0.0"},
        ]

        svc = BinanceService(api_key="k1", api_secret="s1", demo=True, testnet=False, market="futures", allow_env_credentials=False)
        b1 = svc.get_account_balances("BTCUSDT")
        b2 = svc.get_account_balances("ETHUSDT")
        self.assertEqual(b1, {"usdt": 4000.0, "asset": 0.05})
        self.assertEqual(b2, {"usdt": 4000.0, "asset": None})
        mock_client.futures_account_balance.assert_called_once()
        mock_client.futures_position_information.assert_called_once()

        # Simulate Futures User Data Stream ACCOUNT_UPDATE
        acct_key = ("k1", True, False, "futures")
        self.ws_manager._handle_user_message(acct_key, True, {
            "e": "ACCOUNT_UPDATE",
            "a": {
                "B": [{"a": "USDT", "cw": "4250.75"}],
                "P": [{"s": "ETHUSDT", "pa": "1.25", "ep": "2000.0", "up": "12.5"}],
            },
        })
        self.assertEqual(svc.get_account_balances("ETHUSDT"), {"usdt": 4250.75, "asset": 1.25})
        exch_pos = svc.get_exchange_positions()
        self.assertTrue(any(p["symbol"] == "ETHUSDT" and p["side"] == "LONG" and p["qty"] == 1.25 for p in exch_pos))
        mock_client.futures_account_balance.assert_called_once()

    @patch.dict("os.environ", {"BINANCE_USE_WEBSOCKET": "false"})
    @patch("trading.services.binance_service.Client")
    def test_invalid_symbol_error_triggers_cooldown(self, mock_client_cls):
        from trading.services.binance_service import BinanceService

        mock_client = mock_client_cls.return_value
        mock_client.futures_symbol_ticker.side_effect = Exception("APIError(code=-1121): Invalid symbol.")

        svc = BinanceService(api_key="", api_secret="", demo=False, testnet=False, market="futures", allow_env_credentials=False)
        with self.assertRaises(Exception):
            svc.get_ticker_price("TQQQUSDT")
        with self.assertRaises(RuntimeError):
            svc.get_ticker_price("TQQQUSDT")
        mock_client.futures_symbol_ticker.assert_called_once()


class AccountsPageTests(TestCase):
    @patch("trading.views._watchlist_quote")
    def test_account_watchlist_add_list_and_delete(self, mock_quote):
        acct = TradingAccount.objects.create(name="watchlist acct", environment="DEMO", market="futures", leverage=5)
        User = get_user_model()
        admin = User.objects.create_superuser("superadmin_watch", "watch@test.local", "pass1234")
        self.client.force_login(admin)
        mock_quote.return_value = {
            "symbol": "NVDAUSDT", "ok": True, "price": 141.5,
            "high": 146.4, "low": 139.1, "change_pct": 1.2,
        }
        url = reverse("trading:api_account_watchlist", args=[acct.id])
        add = self.client.post(url, data=json.dumps({"symbol": "NVDA"}), content_type="application/json")
        self.assertEqual(add.status_code, 200)
        self.assertTrue(add.json()["created"])
        self.assertEqual(add.json()["item"]["symbol"], "NVDAUSDT")

        listing = self.client.get(url)
        self.assertEqual(listing.status_code, 200)
        items = listing.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["high"], 146.4)
        self.assertEqual(items[0]["change_pct"], 1.2)

        delete = self.client.post(
            reverse("trading:api_account_watchlist_delete", args=[acct.id, items[0]["id"]])
        )
        self.assertEqual(delete.status_code, 200)
        self.assertFalse(WatchlistItem.objects.filter(account=acct).exists())

    @patch("trading.services.ai_coach.validate_suggestions")
    @patch("trading.views._public_client")
    def test_account_watchlist_add_bot_creates_tuned_5m_bot(self, mock_public_client, mock_validate):
        acct = TradingAccount.objects.create(name="watch bot acct", environment="DEMO", market="futures", leverage=5)
        BotConfig.objects.create(
            account=acct, name="source", symbol="NVDAUSDT", interval="5m", strategy_type="stddev",
            strategy_params={"deviation_factor": 1.4, "use_slope": True}, is_active=True,
        )
        item = WatchlistItem.objects.create(account=acct, symbol="AAPLUSDT")
        User = get_user_model()
        admin = User.objects.create_superuser("superadmin_watchbot", "watchbot@test.local", "pass1234")
        self.client.force_login(admin)

        n = 150
        idx = pd.date_range("2026-12-01", periods=n, freq="5min", tz="UTC")
        close = np.linspace(100.0, 110.0, n)
        df = pd.DataFrame(
            {"open": close - 0.5, "high": close + 1.0, "low": close - 1.0, "close": close, "volume": 1.0},
            index=idx,
        )
        mock_public_client.return_value.fetch_klines_history.return_value = df
        mock_validate.return_value = {
            "improved": True, "tested": 7, "changes": {"deviation_factor": 1.8},
            "additions": {}, "removals": [], "after_summary": {"net_pnl": 5.0},
        }

        resp = self.client.post(
            reverse("trading:api_account_watchlist_add_bot", args=[acct.id, item.id])
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["improved"])
        bot = BotConfig.objects.get(account=acct, symbol="AAPLUSDT")
        self.assertEqual(bot.interval, "5m")
        self.assertEqual(bot.strategy_type, "stddev")
        self.assertEqual(float(bot.strategy_params["deviation_factor"]), 1.8)
        self.assertEqual(bot.order_qty, Decimal("1.000000"))

    def test_accounts_page_lists_accounts(self):
        acct = TradingAccount.objects.create(name="nitin", environment="DEMO", market="futures", leverage=5)
        BotConfig.objects.create(account=acct, name="nitin - BTCUSDT EMA Bot", symbol="BTCUSDT", is_active=True)

        anon_resp = self.client.get(reverse("trading:accounts"))
        self.assertEqual(anon_resp.status_code, 200)
        self.assertContains(anon_resp, "nitin")

        User = get_user_model()
        admin = User.objects.create_superuser("superadmin_acct", "acct@test.local", "pass1234")
        self.client.force_login(admin)

        resp = self.client.get(reverse("trading:accounts"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Managed Trading Accounts")
        self.assertContains(resp, "nitin")
        self.assertContains(resp, "1 bots")

    def test_accounts_page_hides_live_and_shows_bot_stats_and_positions(self):
        acct = TradingAccount.objects.create(name="nitin", environment="DEMO", market="futures", leverage=5)
        bot = BotConfig.objects.create(
            account=acct, name="nitin - BTCUSDT StdDev Bot", symbol="BTCUSDT",
            strategy_type="stddev", is_active=True, current_cash=Decimal("1000.00"),
        )
        for pnl, win in ((Decimal("10.00"), True), (Decimal("-5.00"), False)):
            Trade.objects.create(
                bot_config=bot, symbol="BTCUSDT", status="CLOSED", side="LONG",
                entry_time=pd.Timestamp("2026-11-27 10:00:00", tz="UTC"),
                exit_time=pd.Timestamp("2026-11-27 11:00:00", tz="UTC"),
                entry_price=Decimal("100.00"), exit_price=Decimal("110.00"),
                quantity=Decimal("1"), cost=Decimal("100.00"), pnl=pnl, is_win=win,
            )
        Trade.objects.create(
            bot_config=bot, symbol="BTCUSDT", status="OPEN", side="SHORT",
            entry_time=pd.Timestamp("2026-11-27 12:00:00", tz="UTC"),
            entry_price=Decimal("105.00"), quantity=Decimal("1"), cost=Decimal("105.00"),
        )
        TradingAccount.objects.create(name="amol-live", environment="LIVE", market="futures", leverage=5)

        User = get_user_model()
        admin = User.objects.create_superuser("superadmin_breakdown", "breakdown@test.local", "pass1234")
        self.client.force_login(admin)
        resp = self.client.get(reverse("trading:accounts"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Realised P/L")
        self.assertContains(resp, "Open Positions")
        self.assertContains(resp, "BTCUSDT")
        self.assertContains(resp, "StdDev Regression")
        self.assertNotContains(resp, "amol-live")

    def test_account_detail_page_shows_only_that_accounts_bots(self):
        acct1 = TradingAccount.objects.create(name="nitin", environment="DEMO", market="futures", leverage=5)
        acct2 = TradingAccount.objects.create(name="amol", environment="DEMO", market="futures", leverage=5)
        b1 = BotConfig.objects.create(account=acct1, name="nitin - BTCUSDT EMA Bot", symbol="BTCUSDT", is_active=True)
        b2 = BotConfig.objects.create(account=acct2, name="amol - ETHUSDT EMA Bot", symbol="ETHUSDT", is_active=False)
        Trade.objects.create(
            bot_config=b1, symbol="BTCUSDT", status="OPEN", side="LONG",
            entry_time=pd.Timestamp.now(tz="UTC"),
            entry_price=Decimal("60000.00"), quantity=Decimal("0.01"), cost=Decimal("600.00"), notes="nitin-trade",
        )
        Trade.objects.create(
            bot_config=b2, symbol="ETHUSDT", status="OPEN", side="SHORT",
            entry_time=pd.Timestamp.now(tz="UTC"),
            entry_price=Decimal("2000.00"), quantity=Decimal("0.5"), cost=Decimal("1000.00"), notes="amol-trade",
        )

        User = get_user_model()
        admin = User.objects.create_superuser("superadmin_detail", "detail@test.local", "pass1234")
        self.client.force_login(admin)

        resp = self.client.get(reverse("trading:account_detail", args=[acct1.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'value="BTCUSDT"')
        self.assertNotContains(resp, 'value="ETHUSDT"')
        self.assertContains(resp, "nitin-trade")
        self.assertNotContains(resp, "amol-trade")

    def test_bot_update_and_execution_uses_fixed_order_qty(self):
        acct = TradingAccount.objects.create(name="qtyacct", environment="PAPER")
        bot = BotConfig.objects.create(account=acct, name="qtybot", symbol="TSLAUSDT", order_amount_usdt=Decimal("50.00"))

        User = get_user_model()
        admin = User.objects.create_superuser("superadmin_qty", "qty@test.local", "pass1234")
        self.client.force_login(admin)

        resp = self.client.post(
            reverse("trading:update_bot", args=[bot.id]),
            data=json.dumps({"symbol": "TSLAUSDT", "interval": "15m", "fast_ema_period": 20, "slow_ema_period": 50, "order_qty": "2.5", "mode": "PAPER", "mirror_to_demo": True}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        bot.refresh_from_db()
        self.assertEqual(bot.order_qty, Decimal("2.500000"))

        res = ExecutionService.process_signal(bot, {
            "signal": "BUY",
            "timestamp": pd.Timestamp("2026-11-27 12:00:00", tz="UTC"),
            "price": 400.0,
            "fast_ema": 405.0,
            "slow_ema": 395.0,
        })
        self.assertTrue(res["executed"])
        trade = Trade.objects.get(bot_config=bot, status="OPEN")
        self.assertEqual(trade.quantity, Decimal("2.500000"))

    @patch("trading.views.BinanceService")
    def test_chart_bot_id_scopes_dashboard_and_ema_settings(self, mock_bs_cls):
        acct = TradingAccount.objects.create(name="amol", environment="DEMO", market="futures")
        b1 = BotConfig.objects.create(account=acct, name="b1", symbol="BTCUSDT", fast_ema_period=20, slow_ema_period=50, is_active=True)
        b2 = BotConfig.objects.create(account=acct, name="b2", symbol="TSLAUSDT", fast_ema_period=9, slow_ema_period=21, is_active=True)
        Trade.objects.create(
            bot_config=b1, symbol="BTCUSDT", status="OPEN", side="LONG",
            entry_time=pd.Timestamp("2026-11-27 10:00:00", tz="UTC"),
            entry_price=Decimal("60000.00"), quantity=Decimal("0.01"), cost=Decimal("600.00"), notes="btc-only",
        )
        Trade.objects.create(
            bot_config=b2, symbol="TSLAUSDT", status="OPEN", side="LONG",
            entry_time=pd.Timestamp("2026-11-27 10:00:00", tz="UTC"),
            entry_price=Decimal("400.00"), quantity=Decimal("1"), cost=Decimal("400.00"), notes="tsla-only",
        )

        idx = pd.date_range("2026-11-25", periods=30, freq="15min", tz="UTC")
        df = pd.DataFrame({
            "open": [400.0] * 30, "high": [402.0] * 30, "low": [398.0] * 30,
            "close": [400.0 + i for i in range(30)], "volume": [10.0] * 30,
        }, index=idx)
        inst = mock_bs_cls.return_value
        mock_bs_cls.for_bot.return_value = inst
        mock_bs_cls.from_account.return_value = inst
        inst.is_authenticated = False
        inst.is_demo = True
        inst.demo = True
        inst.testnet = False
        inst.market = "futures"
        inst.get_ticker_price.return_value = 429.0
        inst.get_account_balances.return_value = {"usdt": 5000.0, "asset": None}
        inst.fetch_klines.return_value = df

        User = get_user_model()
        admin = User.objects.create_superuser("superadmin_chart", "chart@test.local", "pass1234")
        self.client.force_login(admin)

        dash_resp = self.client.get(reverse("trading:strategy_detail", args=["ema"]) + f"?bot_id={b2.id}")
        self.assertEqual(dash_resp.status_code, 200)
        self.assertNotContains(dash_resp, "btc-only")
        self.assertContains(dash_resp, "TSLAUSDT")

        api_resp = self.client.get(reverse("trading:api_status") + f"?account={acct.id}&bot_id={b2.id}&scope=bot")
        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        self.assertEqual(payload["primary_bot_id"], b2.id)
        self.assertEqual(payload["chart"]["fast_period"], 9)
        self.assertEqual(payload["chart"]["slow_period"], 21)
        self.assertEqual(len(payload["recent_trades"]), 1)
        self.assertEqual(payload["recent_trades"][0]["symbol"], "TSLAUSDT")
        self.assertEqual(payload["recent_trades"][0]["notes"], "tsla-only")

    def test_binance_setup_page_renders(self):
        anon_resp = self.client.get(reverse("trading:binance_setup"))
        self.assertEqual(anon_resp.status_code, 200)
        self.assertContains(anon_resp, "Binance Demo")

        User = get_user_model()
        admin = User.objects.create_superuser("superadmin_setup", "setup@test.local", "pass1234")
        self.client.force_login(admin)

        resp = self.client.get(reverse("trading:binance_setup"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Binance Demo")
        self.assertContains(resp, "Enable Futures")


class OptimizedArchitectureTests(TestCase):
    def setUp(self):
        from trading.services.binance_ws import ws_manager
        self.ws_manager = ws_manager
        self.ws_manager.clear()

    def tearDown(self):
        self.ws_manager.clear()

    @patch("trading.services.binance_service.Client")
    def test_validate_futures_order_enforces_min_notional(self, mock_client_cls):
        from trading.services.binance_service import BinanceService

        mock_client = mock_client_cls.return_value
        mock_client.futures_exchange_info.return_value = {
            "symbols": [{
                "symbol": "BTCUSDT",
                "filters": [
                    {"filterType": "LOT_SIZE", "minQty": "0.0001", "stepSize": "0.0001"},
                    {"filterType": "MIN_NOTIONAL", "notional": "50"},
                ],
            }]
        }
        svc = BinanceService(api_key="", api_secret="", demo=True, testnet=False, market="futures", allow_env_credentials=False)
        ok_low, msg_low = svc.validate_futures_order("BTCUSDT", Decimal("0.0008"), Decimal("60000"))
        self.assertFalse(ok_low)
        self.assertIn("MIN_NOTIONAL", msg_low)

        ok_good, msg_good = svc.validate_futures_order("BTCUSDT", Decimal("0.001"), Decimal("60000"))
        self.assertTrue(ok_good)
        self.assertEqual(msg_good, "")

    def test_candle_close_callback_fires_only_when_closed(self):
        events = []
        self.ws_manager.register_candle_close_callback(lambda env, sym, iv: events.append((env, sym, iv)))
        env_key = (True, False, "futures")

        self.ws_manager._handle_market_message(env_key, {
            "data": {"e": "kline", "s": "BTCUSDT", "k": {"t": 1700000000000, "s": "BTCUSDT", "i": "15m", "o": "60000", "h": "60100", "l": "59900", "c": "60050", "v": "5", "x": False}}
        })
        self.assertEqual(events, [])

        self.ws_manager._handle_market_message(env_key, {
            "data": {"e": "kline", "s": "BTCUSDT", "k": {"t": 1700000000000, "s": "BTCUSDT", "i": "15m", "o": "60000", "h": "60100", "l": "59900", "c": "60080", "v": "7", "x": True}}
        })
        self.assertEqual(events, [(env_key, "BTCUSDT", "15m")])

    @patch("trading.tasks.run_trading_cycle_for_bot")
    def test_reconcile_active_bots_task_dispatches_active_only(self, mock_run_cycle):
        from trading.tasks import reconcile_active_bots_task

        mock_run_cycle.return_value = {"status": "ok"}
        acct = TradingAccount.objects.create(name="celeryacct", is_active=True)
        b_active = BotConfig.objects.create(account=acct, name="b1", symbol="BTCUSDT", is_active=True)
        BotConfig.objects.create(account=acct, name="b2", symbol="ETHUSDT", is_active=False)

        res = reconcile_active_bots_task()
        self.assertEqual(res["dispatched"], 1)
        mock_run_cycle.assert_called_once_with(b_active)

    def test_calculate_rsi_sr_returns_zones_oscillator_and_reverse_rsi(self):
        from trading.services.strategy_service import StrategyService
        idx = pd.date_range("2026-11-28", periods=60, freq="15min", tz="UTC")
        closes = [100.0 + (i * 0.5 if i < 30 else (60 - i) * 0.8) for i in range(60)]
        df = pd.DataFrame({
            "open": closes,
            "high": [c + 1.0 for c in closes],
            "low": [c - 1.0 for c in closes],
            "close": closes,
            "volume": [10.0] * 60,
        }, index=idx)

        res = StrategyService.calculate_rsi_sr(df, tail_n=30)
        self.assertEqual(len(res["rsi"]), 30)
        self.assertEqual(len(res["ob_cross"]), 30)
        self.assertEqual(len(res["os_cross"]), 30)
        self.assertIsNotNone(res["current_rsi"])
        for key in ("70", "60", "50", "40", "30"):
            self.assertIn(key, res["reverse_rsi"])

    def test_calculate_emas_adds_fast_std_bands(self):
        from trading.services.strategy_service import StrategyService
        idx = pd.date_range("2026-11-28", periods=60, freq="15min", tz="UTC")
        closes = [100.0 + (i % 5) * 2.0 for i in range(60)]
        df = pd.DataFrame({
            "open": closes, "high": closes, "low": closes, "close": closes, "volume": [10.0] * 60,
        }, index=idx)
        out = StrategyService.calculate_emas(df, fast_period=9, slow_period=21, vslow_period=50)
        last = out.iloc[-1]
        self.assertGreater(last["EMA_STD_10_UP"], last["EMA_STD_05_UP"])
        self.assertGreater(last["EMA_STD_05_UP"], last["EMA_VSLOW"])
        self.assertGreater(last["EMA_VSLOW"], last["EMA_STD_05_DN"])
        self.assertGreater(last["EMA_STD_05_DN"], last["EMA_STD_10_DN"])

    def test_pullback_strategy_buy_buyclose_sell_sellclose(self):
        from trading.services.strategy_service import StrategyService
        idx = pd.date_range("2026-11-28", periods=65, freq="5min", tz="UTC")
        # Uptrend base above VSlow 50, then red pullback touching 21 EMA, then green bounce
        closes = [100.0 + i * 0.4 for i in range(62)]
        opens = [c - 0.2 for c in closes]
        highs = [c + 0.3 for c in closes]
        lows = [o - 0.2 for o in opens]

        # Row -3 (prev closed): Red candle dipping below Slow 21 EMA
        opens.append(125.0); closes.append(120.0); highs.append(125.2); lows.append(116.0)
        # Row -2 (latest closed): Green reversal candle closing back above Slow 21 EMA and VSlow 50
        opens.append(120.2); closes.append(126.0); highs.append(126.5); lows.append(119.5)
        # Row -1 (forming)
        opens.append(126.0); closes.append(126.2); highs.append(126.5); lows.append(125.8)

        df_buy = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": [10.0] * 65}, index=idx)
        sig_buy = StrategyService.evaluate_latest_signal(df_buy, fast_period=9, slow_period=21, vslow_period=50, open_side=None)
        self.assertEqual(sig_buy["signal"], "BUY")
        self.assertIn("Uptrend", sig_buy["reason"])

        # Now open LONG and test BUYCLOSE on a Red Heikin-Ashi candle closing below the
        # 2nd-last Green Heikin-Ashi candle close.
        df_close = df_buy.copy()
        # Force -2 into a strong down move so its Heikin-Ashi close is red and well below
        # the previous green HA closes.
        df_close.iloc[-2, df_close.columns.get_loc("open")] = 130.0
        df_close.iloc[-2, df_close.columns.get_loc("close")] = 110.0
        sig_close = StrategyService.evaluate_latest_signal(df_close, fast_period=9, slow_period=21, vslow_period=50, open_side="LONG")
        self.assertEqual(sig_close["signal"], "BUYCLOSE")
        self.assertIn("Trailing SL", sig_close["reason"])

        # Test SELLCLOSE on a Green Heikin-Ashi candle closing above the 2nd-last Red close.
        df_short_close = df_buy.copy()
        # Make -5 red, -4 red, -3 green, then force -2 into a strong up move so its
        # Heikin-Ashi close is green and above the previous red HA closes.
        df_short_close.iloc[-5, df_short_close.columns.get_loc("open")] = 121.0
        df_short_close.iloc[-5, df_short_close.columns.get_loc("close")] = 120.0
        df_short_close.iloc[-4, df_short_close.columns.get_loc("open")] = 119.5
        df_short_close.iloc[-4, df_short_close.columns.get_loc("close")] = 118.0
        df_short_close.iloc[-3, df_short_close.columns.get_loc("open")] = 118.2
        df_short_close.iloc[-3, df_short_close.columns.get_loc("close")] = 119.0
        df_short_close.iloc[-2, df_short_close.columns.get_loc("open")] = 110.0
        df_short_close.iloc[-2, df_short_close.columns.get_loc("close")] = 140.0
        sig_short_close = StrategyService.evaluate_latest_signal(df_short_close, fast_period=9, slow_period=21, vslow_period=50, open_side="SHORT")
        self.assertEqual(sig_short_close["signal"], "SELLCLOSE")
        self.assertIn("Trailing SL", sig_short_close["reason"])

        # Test ExecutionService BUYCLOSE closes LONG without opening SHORT
        bot = BotConfig.objects.create(name="stratbot", symbol="SOXLUSDT", mode="PAPER")
        bot.refresh_from_db()
        ExecutionService.process_signal(bot, {
            "signal": "BUY", "timestamp": idx[-3], "price": 126.0, "fast_ema": 124.0, "slow_ema": 122.0,
        })
        self.assertEqual(Trade.objects.filter(bot_config=bot, status="OPEN").count(), 1)
        res_close = ExecutionService.process_signal(bot, {
            "signal": "BUYCLOSE", "timestamp": idx[-2], "price": 130.0, "fast_ema": 126.0, "slow_ema": 123.0,
        })
        self.assertTrue(res_close["executed"])
        self.assertEqual(Trade.objects.filter(bot_config=bot, status="OPEN").count(), 0)
        self.assertEqual(Trade.objects.filter(bot_config=bot, status="CLOSED").count(), 1)

    def test_renko_style_signal_without_price_keys_executes_close(self):
        idx = pd.date_range("2026-12-01", periods=80, freq="5min", tz="UTC")
        bot = BotConfig.objects.create(name="renkobot", symbol="BTCUSDT", mode="PAPER")
        bot.refresh_from_db()

        open_res = ExecutionService.process_signal(bot, {
            "signal": "BUY", "timestamp": idx[-3], "price": 100.0,
            "fast_ema": 100.0, "slow_ema": 100.0,
        })
        self.assertTrue(open_res["executed"])

        renko_payload = {
            "signal": "BUYCLOSE",
            "reason": "Renko Exit: flipped red (3b) at $110.00",
            "price": 110.0,
            "fast_ema": None,
            "slow_ema": None,
            "details": {
                "strategy": "renko",
                "renko_timeframe": "15min",
                "renko_dir": -1,
                "renko_streak": 3,
                "renko_brick_size": 2.5,
                "vwap_1h": 101.0,
                "htf_vwap_timeframe": "1h",
                "is_intrabar_exit": True,
            },
            "active_price": 110.0,
            "timestamp": idx[-2].isoformat(),
            "is_intrabar_exit": True,
        }
        close_res = ExecutionService.process_signal(bot, renko_payload)
        self.assertTrue(close_res["executed"])
        self.assertEqual(Trade.objects.filter(bot_config=bot, status="OPEN").count(), 0)
        self.assertEqual(Trade.objects.filter(bot_config=bot, status="CLOSED").count(), 1)
        sig = SignalLog.objects.filter(bot_config=bot).order_by("-id").first()
        self.assertEqual(sig.details["renko_dir"], -1)
        self.assertEqual(sig.details["renko_streak"], 3)
        self.assertIsNone(sig.fast_ema)
        from trading.presentation import renko_signal_detail_html
        html = renko_signal_detail_html(sig.price, sig.details, sig.message)
        self.assertIn("RED 3b", str(html))
        self.assertIn("VWAP 1h", str(html))

        # Legacy/partial payloads that only expose active_price must still execute.
        bot2 = BotConfig.objects.create(name="renkobot2", symbol="ETHUSDT", mode="PAPER")
        bot2.refresh_from_db()
        ExecutionService.process_signal(bot2, {
            "signal": "BUY", "timestamp": idx[-3], "price": 500.0,
            "fast_ema": 500.0, "slow_ema": 500.0,
        })
        res = ExecutionService.process_signal(bot2, {
            "signal": "BUYCLOSE", "reason": "Renko Exit", "active_price": 510.0,
            "timestamp": idx[-2].isoformat(),
        })
        self.assertTrue(res["executed"])

        # Same ISO-string candle persists across polls; dedupe must not raise on strftime.
        dup = ExecutionService.process_signal(bot2, {
            "signal": "HOLD", "reason": "Renko(15min) RED 1b", "active_price": 510.0,
            "timestamp": idx[-2].isoformat(),
        })
        self.assertFalse(dup["executed"])
        self.assertTrue(dup["duplicate"])

    def test_close_signal_ignored_on_entry_candle(self):
        idx = pd.date_range("2026-12-01", periods=80, freq="5min", tz="UTC")
        bot = BotConfig.objects.create(name="samecandlebot", symbol="BTCUSDT", mode="PAPER")
        bot.refresh_from_db()

        entry_ts = idx[-2]
        open_res = ExecutionService.process_signal(bot, {
            "signal": "SELL", "timestamp": entry_ts, "price": 100.0,
            "fast_ema": 100.0, "slow_ema": 100.0,
        })
        self.assertTrue(open_res["executed"])

        # A close signal on the very same candle must not immediately unwind the entry.
        same = ExecutionService.process_signal(bot, {
            "signal": "SELLCLOSE", "reason": "flipped green", "price": 101.0,
            "timestamp": entry_ts,
        })
        self.assertFalse(same["executed"])
        self.assertEqual(Trade.objects.filter(bot_config=bot, status="OPEN").count(), 1)

        # The next closed candle may close it.
        nxt = ExecutionService.process_signal(bot, {
            "signal": "SELLCLOSE", "reason": "flipped green", "price": 101.0,
            "timestamp": idx[-1],
        })
        self.assertTrue(nxt["executed"])
        self.assertEqual(Trade.objects.filter(bot_config=bot, status="OPEN").count(), 0)

    @patch("trading.views.BinanceService")
    def test_api_backtest_returns_summary_chart_and_signals(self, mock_bs_cls):
        idx = pd.date_range("2026-11-28", periods=80, freq="5min", tz="UTC")
        closes = [100.0 + i * 0.3 for i in range(70)] + [121.0, 118.0, 115.0, 122.0, 124.0, 125.0, 127.0, 126.0, 128.0, 129.0]
        opens = [c - 0.2 for c in closes]
        opens[71] = 121.5; opens[72] = 119.0; opens[73] = 115.5; opens[77] = 127.5
        highs = [max(o, c) + 0.5 for o, c in zip(opens, closes)]
        lows = [min(o, c) - 0.5 for o, c in zip(opens, closes)]
        lows[72] = 112.0; highs[77] = 132.0
        df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": [10.0] * 80}, index=idx)

        inst = mock_bs_cls.return_value
        inst.fetch_klines.return_value = df

        User = get_user_model()
        admin = User.objects.create_superuser("superadmin_bt", "bt@test.local", "pass1234")
        self.client.force_login(admin)

        resp = self.client.post(
            reverse("trading:api_backtest"),
            data=json.dumps({"symbol": "BTCUSDT", "interval": "5m", "fast_ema_period": 9, "slow_ema_period": 21, "vslow_ema_period": 50, "qty": 0.1, "fee_pct": 0.1}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["ok"])
        self.assertIn("summary", payload)
        self.assertIn("chart", payload)
        self.assertGreaterEqual(payload["summary"]["signals_generated"], 1)

    def test_vwap_strategy_service_backtest(self):
        import math
        from trading.services.vwap_strategy_service import VwapStrategyService
        idx = pd.date_range("2026-11-28", periods=120, freq="5min", tz="UTC")
        # Sinusoidal price around 60000 with dips below regression lower band to trigger VWAP BUY + TP/SL
        closes = [60000.0 + 350.0 * math.sin(i / 5.0) for i in range(120)]
        opens = [c - 10.0 for c in closes]
        highs = [max(o, c) + 25.0 for o, c in zip(opens, closes)]
        lows = [min(o, c) - 25.0 for o, c in zip(opens, closes)]
        df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": [100.0] * 120}, index=idx)

        res = VwapStrategyService.run_backtest(df, symbol="BTCUSDT", qty=1.0, fee_pct=0.001)
        self.assertIn("summary", res)
        self.assertIn("recent_trades", res)
        self.assertIn("recent_signals", res)
        self.assertGreaterEqual(res["summary"]["total_trades"], 1)

    def test_stddev_strategy_service_backtest(self):
        import math
        from trading.services.std_dev_strategy_service import StdDevStrategyService
        idx = pd.date_range("2026-11-28", periods=240, freq="5min", tz="UTC")
        closes = [60000.0 + i * 5.0 + 900.0 * math.sin(i / 8.0) for i in range(240)]
        opens = [closes[i - 1] if i > 0 else closes[0] for i in range(240)]
        # Ensure alternating open/close crossovers around the troughs/peaks
        for i in range(1, 240):
            opens[i] = closes[i] - 25.0 if (i % 2 == 0) else closes[i] + 25.0
        highs = [max(o, c) + 30.0 for o, c in zip(opens, closes)]
        lows = [min(o, c) - 30.0 for o, c in zip(opens, closes)]
        df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": [100.0] * 240}, index=idx)

        res = StdDevStrategyService.run_backtest(df, symbol="BTCUSDT", deviation_factor=0.3, rolling=True, use_slope=False, qty=1.0, fee_pct=0.001)
        self.assertIn("summary", res)
        self.assertEqual(res["chart"]["strategy"], "stddev")
        self.assertIn("degree_series", res["chart"])
        self.assertEqual(len(res["chart"]["degree_series"]), len(res["chart"]["timestamps"]))
        self.assertGreaterEqual(res["summary"]["total_trades"], 1)

        res_static = StdDevStrategyService.run_backtest(df, symbol="BTCUSDT", deviation_factor=0.3, rolling=False, use_slope=False, qty=1.0, fee_pct=0.0005)
        self.assertIn("summary", res_static)
        self.assertEqual(res_static["chart"]["strategy"], "stddev")

    def test_stddev_bot_pages_and_simulation_payload(self):
        """Chart payload, sim page, and sim API all use the bot's saved StdDev params."""
        import re
        from django.test import RequestFactory
        from trading import views

        bot = BotConfig.objects.create(
            name="Sim BTC", symbol="BTCUSDT", interval="5m", strategy_type="stddev",
            strategy_params={"stop_loss_sigma": 2.5, "slope_decay_deg": 10.0},
            mode="PAPER", is_active=True,
        )
        n = 160
        idx = pd.date_range("2026-12-09", periods=n, freq="5min", tz="UTC")
        close = 3000.0 + np.cumsum(np.sin(np.arange(n) / 5.0) * 2.0)
        df = pd.DataFrame({
            "open": close - 1.0, "high": close + 3.0, "low": close - 3.0,
            "close": close, "volume": [100.0] * n,
        }, index=idx)
        client = MagicMock(fetch_klines_history=MagicMock(return_value=df), is_demo=False, testnet=False)
        api_client = MagicMock(fetch_klines_history=MagicMock(return_value=df))
        mock_cls = MagicMock()
        mock_cls.for_bot.return_value = client
        mock_cls.return_value = api_client
        with patch("trading.views.BinanceService", mock_cls):
            chart = views.bot_trades_chart_view(RequestFactory().get("/"), bot_id=bot.id)
            sim = views.bot_simulate_view(RequestFactory().get("/"), bot_id=bot.id)
            api = views.api_bot_simulate_view(RequestFactory().post("/"), bot_id=bot.id)
        self.assertEqual((chart.status_code, sim.status_code, api.status_code), (200, 200, 200))
        html = chart.content.decode("utf-8", "ignore")
        payload = json.loads(re.search(r'id="bot-trades-data"[^>]*>(.*?)</script>', html, re.S).group(1))
        self.assertEqual(payload["sim_config"]["params"]["stop_loss_sigma"], 2.5)
        self.assertIn("Min Deg", [row["label"] for row in payload["param_rows"]])
        sim_html = sim.content.decode("utf-8", "ignore")
        for token in ('data-sim-page="1"', "simulate3d.js", 'id="sim-canvas"', "AI Coach", "Fit All"):
            self.assertIn(token, sim_html)
        data = json.loads(api.content)
        self.assertTrue(data.get("ok"), data.get("error"))
        self.assertEqual(data["sim_meta"]["symbol"], "BTCUSDT")
        self.assertIn("degree_series", data["chart"])

    def test_trades_replay_uses_actual_trades(self):
        """The trades-chart page replays real executed trades in the simulator payload shape."""
        from django.test import RequestFactory
        from trading import views

        bot = BotConfig.objects.create(
            name="Replay BTC", symbol="BTCUSDT", interval="5m", strategy_type="stddev",
            strategy_params={"stop_loss_sigma": 2.5, "slope_decay_deg": 20.0},
            mode="PAPER", is_active=True,
        )
        n = 160
        idx = pd.date_range("2026-12-09", periods=n, freq="5min", tz="UTC")
        close = 3000.0 + np.cumsum(np.sin(np.arange(n) / 5.0) * 2.0)
        df = pd.DataFrame({
            "open": close - 1.0, "high": close + 3.0, "low": close - 3.0,
            "close": close, "volume": [100.0] * n,
        }, index=idx)
        Trade.objects.create(
            bot_config=bot, symbol="BTCUSDT", status="CLOSED", side="LONG",
            entry_time=idx[10], entry_price=float(close[10]), quantity=1.0, cost=float(close[10]),
            exit_time=idx[20], exit_price=float(close[20]), pnl=12.5, pnl_pct=0.5, is_win=True,
            notes="actual trade",
        )
        client = MagicMock(fetch_klines_history=MagicMock(return_value=df), is_demo=False, testnet=False)
        mock_cls = MagicMock()
        mock_cls.for_bot.return_value = client
        with patch("trading.views.BinanceService", mock_cls), \
             patch("trading.views._public_client", return_value=client), \
             patch.dict("trading.views._PUBLIC_CLIENTS", {}, clear=True):
            page = views.bot_trades_chart_view(RequestFactory().get("/"), bot_id=bot.id)
            resp = views.api_bot_trades_replay_view(
                RequestFactory().post("/", data=json.dumps({"params": {}}), content_type="application/json"),
                bot_id=bot.id,
            )
        self.assertEqual(page.status_code, 200)
        html = page.content.decode("utf-8", "ignore")
        self.assertIn("Executed Trades Replay", html)
        data = json.loads(resp.content)
        self.assertTrue(data.get("ok"), data.get("error"))
        self.assertEqual(data["sim_meta"]["source"], "trades")
        self.assertEqual(data["summary"]["total_trades"], 1)
        self.assertEqual(data["summary"]["net_pnl"], 12.5)
        self.assertEqual(data["recent_trades"][0]["status"], "CLOSED")
        self.assertEqual(len(data["chart"]["trade_markers"]), 1)
        self.assertIn("degree_series", data["chart"])

    def test_update_bot_persists_all_stddev_parameters(self):
        from django.test import RequestFactory
        from trading import views

        bot = BotConfig.objects.create(
            name="Params BTC", symbol="SOXLUSDT", interval="1h", strategy_type="stddev",
            strategy_params={}, mode="PAPER", is_active=True,
        )
        params = {
            "deviation_factor": 1.95, "chunk_size": 350, "rolling": False,
            "min_degree": 25.0, "use_slope": True, "slope_lookback": 40,
            "entry_vwap_window": 40, "exit_vwap_window": 30,
            "entry_confirm_bars": 2, "exit_confirm_bars": 2,
            "exit_body_multiplier": 1.5, "stop_loss_sigma": 3.5,
            "profit_arm_sigma": 2.3, "profit_giveback_sigma": 0.8,
            "slope_decay_deg": 25.0, "exit_trend_gate": 2,
        }
        resp = views.update_bot_view(
            RequestFactory().post("/", data=json.dumps({"strategy_params": params}), content_type="application/json"),
            bot_id=bot.id,
        )
        self.assertEqual(resp.status_code, 200)
        bot.refresh_from_db()
        for key, value in params.items():
            self.assertEqual(bot.strategy_params.get(key), value, key)

    def test_ai_simulation_view_builds_log_and_sanitizes_suggestions(self):
        from django.test import RequestFactory
        from trading import views

        bot = BotConfig.objects.create(
            name="AI Sim BTC", symbol="BTCUSDT", interval="5m", strategy_type="stddev",
            strategy_params={"stop_loss_sigma": 2.5, "slope_decay_deg": 20.0},
            mode="PAPER", is_active=True,
        )
        n = 160
        idx = pd.date_range("2026-12-09", periods=n, freq="5min", tz="UTC")
        close = 3000.0 + np.cumsum(np.sin(np.arange(n) / 5.0) * 2.0)
        df = pd.DataFrame({
            "open": close - 1.0, "high": close + 3.0, "low": close - 3.0,
            "close": close, "volume": [100.0] * n,
        }, index=idx)
        api_client = MagicMock(fetch_klines_history=MagicMock(return_value=df))
        mock_cls = MagicMock()
        mock_cls.return_value = api_client
        report = {
            "diagnosis": "Gives back profit.",
            "mistakes": ["Profit guard too wide"],
            "suggested_changes": {
                "profit_arm_sigma": 99,
                "stop_loss_sigma": 0.01,
                "use_slope": "false",
                "not_a_param": 1,
            },
            "expected_effect": "Protect more profit.",
        }
        body = json.dumps({
            "params": {},
            "chart_image": "data:image/png;base64,AAAA",
        })
        with patch("trading.views.BinanceService", mock_cls), patch(
            "trading.services.ai_coach._call_gemini",
            return_value=(json.dumps(report), "test-model"),
        ), patch(
            "trading.services.ai_coach.validate_suggestions",
            side_effect=lambda bot, df, overrides, sugg, additions, removals, qty, fee: {
                "changes": sugg,
                "additions": additions,
                "removals": removals,
                "after_summary": {"net_pnl": 1.0},
                "improved": True,
                "tested": 1,
            },
        ):
            resp = views.api_bot_simulate_ai_view(
                RequestFactory().post("/", data=body, content_type="application/json"),
                bot_id=bot.id,
            )
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content)
        self.assertTrue(data.get("ok"), data.get("error"))
        self.assertIn("=== SIMULATION LOG ===", data["log"])
        self.assertIn("--- SUMMARY ---", data["log"])
        self.assertEqual(data["report"]["diagnosis"], "Gives back profit.")
        self.assertEqual(data["suggestions"]["profit_arm_sigma"], 2.0)
        self.assertEqual(data["suggestions"]["stop_loss_sigma"], 0.5)
        self.assertIs(data["suggestions"]["use_slope"], False)
        self.assertNotIn("not_a_param", data["suggestions"])

        stored = AIAnalysisLog.objects.filter(bot_config=bot).first()
        self.assertIsNotNone(stored)
        self.assertTrue(stored.improved)
        self.assertEqual(stored.validated_tested, 1)
        self.assertEqual(stored.before_summary.get("total_trades"), data["before_summary"].get("total_trades"))
        self.assertEqual(stored.after_summary.get("net_pnl"), 1.0)
        self.assertIn("profit_arm_sigma", stored.suggestions)
        bot.refresh_from_db()
        self.assertEqual(bot.strategy_params.get("profit_arm_sigma"), 2.0)
        self.assertEqual(bot.strategy_params.get("stop_loss_sigma"), 0.5)

        history_resp = views.api_bot_simulate_ai_history_view(
            RequestFactory().get("/"), bot_id=bot.id,
        )
        history = json.loads(history_resp.content)
        self.assertTrue(history["ok"])
        self.assertEqual(len(history["history"]), 1)
        self.assertEqual(history["history"][0]["id"], stored.id)
        self.assertEqual(history["history"][0]["after_summary"]["net_pnl"], 1.0)

    def test_stddev_slope_uses_recent_close_window(self):
        """Slope/degree must follow the last N closes, not the full history."""
        from trading.services.std_dev_strategy_service import StdDevStrategyService

        n = 120
        idx = pd.date_range("2026-11-28", periods=n, freq="5min", tz="UTC")
        close = np.concatenate([np.linspace(70000, 65000, 70), np.linspace(65000, 68000, 50)])
        open_ = close - 10.0
        high = np.maximum(open_, close) + 20.0
        low = np.minimum(open_, close) - 20.0
        df = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": [100.0] * n},
            index=idx,
        )

        recent = StdDevStrategyService.prepare_dataframe(
            df, deviation_factor=1.4, rolling=True, slope_lookback=50
        )
        self.assertEqual(recent["slope"].iloc[-1], "positive")
        self.assertGreater(float(recent["degree"].iloc[-1]), 35.0)

        long_window = StdDevStrategyService.prepare_dataframe(
            df, deviation_factor=1.4, rolling=True, slope_lookback=100
        )
        self.assertEqual(long_window["slope"].iloc[-1], "negative")

    def test_stddev_signal_ladder_slots_close_and_colors(self):
        """The Signal Stream ladder inserts Close in its band, with colored badges."""
        from trading.presentation import stddev_band_ladder_html

        html = str(stddev_band_ladder_html(
            price=105.0,
            fast_ema=100.0,   # middle
            slow_ema=110.0,   # +1σ
            message="[StdDev] S+ 55.2° | Wait (FLAT) | ...",
        ))
        self.assertIn("bg-emerald-500/20", html)   # positive slope = light green
        self.assertIn("bg-amber-400/25", html)     # close highlighted amber
        self.assertIn("S+ 55.2°", html)
        self.assertLess(html.index("Mid"), html.index("Close"))
        self.assertLess(html.index("Close"), html.index("+1σ"))
    def test_stddev_trailing_ignores_wick_and_rides_trend(self):
        """A wick to +2σ must not arm a breakeven stop; trailing should ride closes."""
        from trading.services.std_dev_strategy_service import StdDevStrategyService as S

        def row(close, high=None, low=None):
            return pd.Series({
                "high": high if high is not None else close,
                "low": low if low is not None else close,
                "close": close,
                "middle": 47175.40,
                "upper": 47418.38,
                "lower": 46932.41,
                "uppertwo": 47661.36,
                "lowertwo": 46689.43,
                "deviation": 242.98,
                "slope": "positive",
                "degree": 60.0,
            })

        # Wick above +2σ but a close below entry: must NOT arm/exit (old bug: -$0.49 fee stop).
        state = {"entry_price": 47584.0, "entry_dev": 242.98}
        sig, _ = S._step_trailing_exit(
            "LONG", row(close=47582.0, high=47680.0, low=47530.0), state,
            stop_loss_sigma=1.25, trail_sigma=1.0,
        )
        self.assertIsNone(sig)
        self.assertFalse(state.get("trailing_active", False))

        # A close beyond +2σ arms the trail at peak_close - 1σ (not breakeven).
        state = {"entry_price": 47584.0, "entry_dev": 242.98}
        sig, _ = S._step_trailing_exit(
            "LONG", row(close=47700.0, high=47710.0), state,
            stop_loss_sigma=1.25, trail_sigma=1.0,
        )
        self.assertIsNone(sig)
        self.assertTrue(state["trailing_active"])
        self.assertAlmostEqual(state["trail_stop"], 47700.0 - 242.98, places=2)

        # A higher close ratchets the trail up; only a real give-back exits.
        sig, _ = S._step_trailing_exit(
            "LONG", row(close=47780.0, high=47790.0), state,
            stop_loss_sigma=1.25, trail_sigma=1.0,
        )
        self.assertIsNone(sig)
        self.assertAlmostEqual(state["trail_stop"], 47780.0 - 242.98, places=2)

        sig, reason = S._step_trailing_exit(
            "LONG", row(close=47500.0, high=47510.0, low=47490.0), state,
            stop_loss_sigma=1.25, trail_sigma=1.0,
        )
        self.assertEqual(sig, "BUYCLOSE")
        self.assertIn("Trailing", reason)

    def test_stddev_slope_and_profit_trail_exits(self):
        """Slope-decay, wide-stop, and profit-trail exits behave as expected."""
        from trading.services.std_dev_strategy_service import StdDevStrategyService as S

        def row(c, deg, mid=100.0):
            return pd.Series({
                "high": c, "low": c, "close": c, "middle": mid, "upper": 101.0,
                "lower": 99.0, "uppertwo": 120.0, "lowertwo": 80.0, "deviation": 1.0,
                "slope": "positive" if deg >= 0 else "negative", "degree": deg,
            })

        state = lambda deg: {"entry_price": 100.0, "entry_dev": 1.0, "entry_degree": deg}
        self.assertIsNone(S._step_trailing_exit("LONG", row(100.0, 61.0), state(70.0), slope_exit_mid_confirm=True)[0])
        self.assertEqual(S._step_trailing_exit("LONG", row(99.5, 59.0), state(70.0), slope_exit_mid_confirm=True)[0], "BUYCLOSE")
        self.assertEqual(S._step_trailing_exit("SHORT", row(100.5, -59.0), state(-70.0), slope_exit_mid_confirm=True)[0], "SELLCLOSE")
        self.assertIsNone(S._step_trailing_exit("LONG", row(98.5, 69.0), state(70.0), slope_exit_mid_confirm=False)[0])

        st = state(70.0)
        self.assertIsNone(S._step_trailing_exit("LONG", row(101.1, 70.0), st, profit_lock_sigma=1.0, profit_lock_gap_sigma=0.75)[0])
        self.assertAlmostEqual(st["lock_stop"], 100.35, places=2)
        self.assertIsNone(S._step_trailing_exit("LONG", row(100.4, 70.0), st, profit_lock_sigma=1.0, profit_lock_gap_sigma=0.75)[0])
        sig, reason = S._step_trailing_exit("LONG", row(100.3, 70.0), st, profit_lock_sigma=1.0, profit_lock_gap_sigma=0.75)
        self.assertEqual(sig, "BUYCLOSE")
        self.assertIn("Profit Trail", reason)

    def test_find_pivots_uses_two_bars_each_side(self):
        from trading.services.pivots import find_pivots

        high = [1, 2, 3, 4, 5, 4, 3, 2, 3, 4, 3, 2]
        low = [0, 1, 2, 3, 4, 3, 2, 1, 2, 3, 2, 1]
        pivots = find_pivots(high, low, left=2, right=2)
        self.assertEqual(
            [(p["index"], p["kind"], p["price"]) for p in pivots],
            [(4, "high", 5.0), (7, "low", 1.0), (9, "high", 4.0)],
        )

    def test_stddev_pivots_require_2sigma_band(self):
        from trading.services.pivots import find_stddev_pivots

        high = [1, 2, 3, 4, 5, 4, 3, 2, 3, 4, 3, 2]
        low = [0, 1, 2, 3, 4, 3, 2, 1, 2, 3, 2, 1]
        # Index 4 is a GREEN high pivot; band-only filter should still keep it.
        open_ = [1, 2, 3, 4, 4.8, 4, 3, 0.8, 3, 3.2, 3, 2]
        close = [1, 2, 3, 4, 4.95, 4, 3, 1.2, 3, 2.8, 3, 2]
        uppertwo = [10.0] * 12
        lowertwo = [-9.0] * 12
        uppertwo[4] = 4.5   # high pivot at 4 is above +2σ
        uppertwo[9] = 5.0   # high pivot at 9 is NOT above +2σ -> filtered
        lowertwo[7] = 1.5   # low pivot at 7 is below -2σ

        df = pd.DataFrame({
            "open": open_, "high": high, "low": low, "close": close,
            "uppertwo": uppertwo, "lowertwo": lowertwo,
        })
        pivots = find_stddev_pivots(df, left=2, right=2)
        self.assertEqual(
            [(p["index"], p["kind"], p["price"]) for p in pivots],
            [(4, "high", 5.0), (7, "low", 1.0)],
        )
        # Optional colour confirmation drops the green high pivot at index 4.
        reversal = find_stddev_pivots(df, left=2, right=2, require_reversal=True)
        self.assertEqual(
            [(p["index"], p["kind"], p["price"]) for p in reversal],
            [(7, "low", 1.0)],
        )

        # With sigma=1.0, pivots outside ±1σ (index 9 above +1σ) are also included and tagged.
        df["upper"] = [10.0] * 12
        df["lower"] = [-9.0] * 12
        df.loc[4, "upper"] = 3.5
        df.loc[9, "upper"] = 3.5
        df.loc[7, "lower"] = 2.0
        one_sigma = find_stddev_pivots(df, left=2, right=2, sigma=1.0)
        self.assertEqual(
            [(p["index"], p["kind"], p["band"]) for p in one_sigma],
            [(4, "high", "2σ"), (7, "low", "2σ"), (9, "high", "1σ")],
        )

    def test_stddev_entries_follow_vwap_crossover(self):
        import numpy as np

        from trading.services.std_dev_strategy_service import StdDevStrategyService

        n = 360
        idx = pd.date_range("2026-12-01", periods=n, freq="5min", tz="UTC")
        close = 2000.0 + 30.0 * np.sin(np.arange(n) / 8.0) + 40.0 * np.sin(np.arange(n) / 35.0)
        open_ = np.concatenate(([close[0]], close[:-1]))
        high = np.maximum(open_, close) + 2.0
        low = np.minimum(open_, close) - 2.0
        df = pd.DataFrame({
            "open": open_, "high": high, "low": low,
            "close": close, "volume": [10.0] * n,
        }, index=idx)
        out = StdDevStrategyService.prepare_dataframe(
            df, deviation_factor=0.7, chunk_size=120, rolling=True, use_slope=False,
        )
        prev_close = out["close"].shift(1)
        prev_vwap = out["vwap"].shift(1)
        up_cross = (out["close"] > out["vwap"]) & (prev_close <= prev_vwap) & (out["close"] > out["open"])
        down_cross = (out["close"] < out["vwap"]) & (prev_close >= prev_vwap) & (out["close"] < out["open"])
        confirm_up = up_cross.shift(1).fillna(False) & (out["close"] > out["vwap"]) & (out["close"] > out["open"]) & (out["close"] > out["vwap_1h"])
        confirm_dn = down_cross.shift(1).fillna(False) & (out["close"] < out["vwap"]) & (out["close"] < out["open"]) & (out["close"] < out["vwap_1h"])
        expected_buys = set(np.where(confirm_up.to_numpy())[0].tolist())
        expected_sells = set(np.where(confirm_dn.to_numpy())[0].tolist())
        actual_buys = set(np.where(~np.isnan(out["buy_signal"]))[0].tolist())
        actual_sells = set(np.where(~np.isnan(out["sell_signal"]))[0].tolist())
        self.assertTrue(expected_buys and expected_sells)
        self.assertEqual(actual_buys, expected_buys)
        self.assertEqual(actual_sells, expected_sells)
        self.assertTrue(all(out["close"].iloc[i] > out["vwap_1h"].iloc[i] for i in actual_buys))
        self.assertTrue(all(out["close"].iloc[i] < out["vwap_1h"].iloc[i] for i in actual_sells))

    def test_renko_strategy_service_backtest_and_signal(self):
        import numpy as np

        from trading.services.renko_strategy_service import RenkoStrategyService

        n = 360
        idx = pd.date_range("2026-12-01", periods=n, freq="5min", tz="UTC")
        close = 2000.0 + 30.0 * np.sin(np.arange(n) / 8.0) + 40.0 * np.sin(np.arange(n) / 35.0)
        open_ = np.concatenate(([close[0]], close[:-1]))
        high = np.maximum(open_, close) + 2.0
        low = np.minimum(open_, close) - 2.0
        df = pd.DataFrame({
            "open": open_, "high": high, "low": low,
            "close": close, "volume": [10.0] * n,
        }, index=idx)
        res = RenkoStrategyService.run_backtest(df, symbol="BTCUSDT", qty=1.0, fee_pct=0.0005)
        self.assertEqual(res["chart"]["strategy"], "renko")
        self.assertGreater(res["chart"]["renko_brick_size"], 0)
        self.assertGreaterEqual(res["summary"]["total_trades"], 1)
        sig = RenkoStrategyService.evaluate_latest_signal(df)
        self.assertIn(sig["signal"], ("BUY", "SELL", "HOLD"))

        # Missed close catch-up: if a Renko flip occurred after entry_time and reverted before now, still close.
        down_then_up = list(close[:-6]) + [close[-7] - 120.0, close[-7] - 160.0, close[-7] - 180.0, close[-7] - 120.0, close[-7] - 40.0, close[-7] + 20.0]
        df_missed = pd.DataFrame({
            "open": [down_then_up[0]] + down_then_up[:-1],
            "high": [p + 2.0 for p in down_then_up],
            "low": [p - 2.0 for p in down_then_up],
            "close": down_then_up,
            "volume": [10.0] * n,
        }, index=idx)
        missed = RenkoStrategyService.evaluate_latest_signal(
            df_missed,
            open_side="LONG",
            open_entry_time=idx[-8],
            open_entry_price=down_then_up[-8],
        )
        self.assertEqual(missed["signal"], "BUYCLOSE")

    def test_renko_evaluate_ignores_in_progress_candle(self):
        import numpy as np

        from trading.services.renko_strategy_service import RenkoStrategyService

        n = 160
        now = pd.Timestamp.now(tz="UTC").floor("5min")
        idx = pd.date_range(end=now, periods=n, freq="5min", tz="UTC")
        close = 2000.0 + 30.0 * np.sin(np.arange(n) / 8.0)
        open_ = np.concatenate(([close[0]], close[:-1]))
        df = pd.DataFrame({
            "open": open_,
            "high": np.maximum(open_, close) + 2.0,
            "low": np.minimum(open_, close) - 2.0,
            "close": close,
            "volume": [10.0] * n,
        }, index=idx)

        with_progress = RenkoStrategyService.evaluate_latest_signal(df, interval="5m")
        closed_only = RenkoStrategyService.evaluate_latest_signal(df.iloc[:-1], interval="5m")
        self.assertEqual(with_progress["signal"], closed_only["signal"])
        self.assertEqual(with_progress["timestamp"], idx[-2].isoformat())

    def test_renko_profit_lock_closes_short_before_giving_back(self):
        from trading.services.renko_strategy_service import RenkoStrategyService as R

        def row(close_p, rd=-1, st=1):
            return pd.Series({
                "close": close_p, "open": close_p, "renko_dir": rd, "renko_streak": st,
                "name": pd.Timestamp("2026-12-23 15:00", tz="UTC"),
            })

        # SHORT entry 100, brick 5. Arm at 1 brick (price 95), give back 1 brick.
        state = {"entry_price": 100.0}
        sig, _ = R._step_exit(
            "SHORT", row(90.0), state, 5.0,
            exit_bricks=99, profit_arm_bricks=1.0, profit_giveback_bricks=1.0,
        )
        self.assertIsNone(sig)
        self.assertTrue(state.get("profit_armed"))
        self.assertEqual(state.get("profit_trough"), 90.0)

        # 94.9 is still inside the lock (trough 90 + 5 = 95).
        sig, _ = R._step_exit(
            "SHORT", row(94.9), state, 5.0,
            exit_bricks=99, profit_arm_bricks=1.0, profit_giveback_bricks=1.0,
        )
        self.assertIsNone(sig)

        # 95.1 crosses the lock -> close the short in profit.
        sig, reason = R._step_exit(
            "SHORT", row(95.1), state, 5.0,
            exit_bricks=99, profit_arm_bricks=1.0, profit_giveback_bricks=1.0,
        )
        self.assertEqual(sig, "SELLCLOSE")
        self.assertIn("Profit Lock", reason)

    def test_renko_two_brick_stop_ignores_one_brick_flip(self):
        from trading.services.renko_strategy_service import RenkoStrategyService as R

        def row(close_p, rd=-1, st=1):
            return pd.Series({
                "close": close_p, "open": close_p, "renko_dir": rd, "renko_streak": st,
                "name": pd.Timestamp("2026-12-23 15:00", tz="UTC"),
            })

        # LONG entry 100, brick 5, stop/exit = 2 bricks.
        state = {"entry_price": 100.0}
        # A single red brick is noise, not an exit.
        sig, _ = R._step_exit("LONG", row(98, rd=-1, st=1), state, 5.0, exit_bricks=2, stop_loss_bricks=2.0)
        self.assertIsNone(sig)
        # A 2-brick red run closes.
        sig, _ = R._step_exit("LONG", row(91, rd=-1, st=2), state, 5.0, exit_bricks=2, stop_loss_bricks=2.0)
        self.assertEqual(sig, "BUYCLOSE")
        # Price 2 bricks below entry hits the hard stop even before a flip.
        sig, reason = R._step_exit("LONG", row(89, rd=-1, st=1), state, 5.0, exit_bricks=2, stop_loss_bricks=2.0)
        self.assertEqual(sig, "BUYCLOSE")
        self.assertIn("Hard SL", reason)

        # SHORT entry 100: a single green brick is noise.
        state = {"entry_price": 100.0}
        sig, _ = R._step_exit("SHORT", row(102, rd=1, st=1), state, 5.0, exit_bricks=2, stop_loss_bricks=2.0)
        self.assertIsNone(sig)
        sig, _ = R._step_exit("SHORT", row(111, rd=1, st=1), state, 5.0, exit_bricks=2, stop_loss_bricks=2.0)
        self.assertEqual(sig, "SELLCLOSE")

    def test_stddev_reversal_exit_closes_on_vwap_cross(self):
        from trading.services.std_dev_strategy_service import StdDevStrategyService as S

        def row(close_p, open_p, vwap, slope, degree, dev=1.0, exit_vwap=None, long_exit=False, short_exit=False):
            return pd.Series({
                "close": close_p, "open": open_p, "vwap": vwap, "middle": vwap,
                "exit_vwap": vwap if exit_vwap is None else exit_vwap,
                "deviation": dev, "slope": slope, "degree": degree, "body_avg": 1.0,
                "exit_long_signal": long_exit, "exit_short_signal": short_exit,
            })

        state = {"entry_price": 101.0, "entry_dev": 1.0, "entry_degree": 40.0}
        prev = row(100.0, 100.0, 100.0, "positive", 40.0)
        # No confirmed exit signal -> hold.
        self.assertIsNone(S._step_reversal_exit("LONG", row(99.0, 101.0, 100.0, "positive", 39.0), prev, state, stop_loss_sigma=2.5)[0])
        # Confirmed long-exit signal from the separate exit VWAP -> close even if slope is positive.
        self.assertEqual(
            S._step_reversal_exit("LONG", row(99.0, 101.0, 100.0, "positive", 39.0, long_exit=True), prev, state, stop_loss_sigma=2.5)[0],
            "BUYCLOSE",
        )
        # Confirmed short-exit signal from the separate exit VWAP -> close even if slope is negative.
        self.assertIsNone(S._step_reversal_exit("SHORT", row(101.0, 99.0, 100.0, "negative", -39.0), prev, state, stop_loss_sigma=2.5)[0])
        self.assertEqual(
            S._step_reversal_exit("SHORT", row(101.0, 99.0, 100.0, "negative", -39.0, short_exit=True), prev, state, stop_loss_sigma=2.5)[0],
            "SELLCLOSE",
        )

    def test_stddev_profit_guard_never_arms_below_entry(self):
        from trading.services.std_dev_strategy_service import StdDevStrategyService as S

        def row(close_p, open_p, high_p=None, low_p=None, vwap=100.0, slope="positive", degree=40.0, dev=1.0):
            return pd.Series({
                "close": close_p, "open": open_p,
                "high": close_p if high_p is None else high_p,
                "low": close_p if low_p is None else low_p,
                "vwap": vwap, "middle": vwap, "exit_vwap": vwap,
                "deviation": dev, "slope": slope, "degree": degree, "body_avg": 1.0,
                "exit_long_signal": False, "exit_short_signal": False,
            })

        state = {"entry_price": 102.0, "entry_dev": 1.0, "entry_degree": 40.0}
        prev = row(101.5, 101.0)
        # Price is below entry but above vwap+arm*σ: must NOT arm a "profit" guard.
        sig, _ = S._step_reversal_exit(
            "LONG", row(101.0, 101.5, high_p=101.6), prev, state,
            stop_loss_sigma=0.0, profit_arm_sigma=1.2, profit_giveback_sigma=0.25, exit_trend_gate=0,
        )
        self.assertIsNone(sig)

        # Real profit arms the guard; a huge giveback is floored at entry (breakeven).
        prev2 = row(103.0, 102.5, high_p=103.2)
        sig2, _ = S._step_reversal_exit(
            "LONG", row(103.0, 102.5, high_p=103.2), prev2, state,
            stop_loss_sigma=0.0, profit_arm_sigma=1.2, profit_giveback_sigma=2.0, exit_trend_gate=0,
        )
        self.assertIsNone(sig2)
        sig3, reason3 = S._step_reversal_exit(
            "LONG", row(101.5, 102.0, high_p=102.0), prev2, state,
            stop_loss_sigma=0.0, profit_arm_sigma=1.2, profit_giveback_sigma=2.0, exit_trend_gate=0,
        )
        self.assertEqual(sig3, "BUYCLOSE")
        self.assertIn("$102.00", reason3)

    def test_stddev_exit_trend_gate_protects_valid_trend(self):
        from trading.services.std_dev_strategy_service import StdDevStrategyService as S

        def row(close_p, open_p, slope, degree, long_exit=True, short_exit=False):
            return pd.Series({
                "close": close_p, "open": open_p, "vwap": 100.0, "middle": 100.0,
                "exit_vwap": 100.0, "deviation": 1.0, "slope": slope, "degree": degree,
                "body_avg": 1.0, "exit_long_signal": long_exit, "exit_short_signal": short_exit,
            })

        # A profitable LONG with a still-positive slope must not be cut by the VWAP cross (gate 4).
        state = {"entry_price": 100.0, "entry_dev": 1.0, "entry_degree": 50.0}
        prev = row(101.0, 100.0, "positive", 50.0, long_exit=False)
        sig, _ = S._step_reversal_exit(
            "LONG", row(101.0, 102.0, "positive", 45.0), prev, state,
            exit_trend_gate=4, profit_arm_sigma=0.0, profit_giveback_sigma=0.0,
        )
        self.assertIsNone(sig)
        # Once the slope flips, the same cross is allowed.
        sig, _ = S._step_reversal_exit(
            "LONG", row(99.0, 100.0, "negative", -10.0), prev, state,
            exit_trend_gate=4, profit_arm_sigma=0.0, profit_giveback_sigma=0.0,
        )
        self.assertEqual(sig, "BUYCLOSE")
        # A losing LONG is still cut immediately even while the slope is positive.
        state = {"entry_price": 102.0, "entry_dev": 1.0, "entry_degree": 50.0}
        sig, _ = S._step_reversal_exit(
            "LONG", row(101.0, 102.0, "positive", 45.0), prev, state,
            exit_trend_gate=4, profit_arm_sigma=0.0, profit_giveback_sigma=0.0,
        )
        self.assertEqual(sig, "BUYCLOSE")
        # Decay gate (2) allows the VWAP exit only after the angle has dropped 20 degrees.
        state = {"entry_price": 100.0, "entry_dev": 1.0, "entry_degree": 50.0}
        self.assertIsNone(
            S._step_reversal_exit(
                "LONG", row(101.0, 102.0, "positive", 40.0), prev, state,
                exit_trend_gate=2, slope_decay_deg=20.0, profit_arm_sigma=0.0, profit_giveback_sigma=0.0,
            )[0]
        )
        self.assertEqual(
            S._step_reversal_exit(
                "LONG", row(99.0, 100.0, "positive", 25.0), prev, state,
                exit_trend_gate=2, slope_decay_deg=20.0, profit_arm_sigma=0.0, profit_giveback_sigma=0.0,
            )[0],
            "BUYCLOSE",
        )

    def test_stddev_profit_guard_locks_large_winner(self):
        from trading.services.std_dev_strategy_service import StdDevStrategyService as S

        def row(close_p, open_p, vwap, slope, degree, dev=1.0):
            return pd.Series({
                "close": close_p, "open": open_p, "vwap": vwap, "middle": vwap,
                "deviation": dev, "slope": slope, "degree": degree, "body_avg": 1.0,
            })

        state = {"entry_price": 100.0, "entry_dev": 1.0, "entry_degree": 40.0}
        prev = row(100.0, 100.0, 99.0, "positive", 40.0)
        self.assertIsNone(
            S._step_reversal_exit(
                "LONG", row(103.0, 102.0, 101.0, "positive", 45.0), prev, state,
                profit_arm_sigma=2.0, profit_giveback_sigma=1.25,
            )[0]
        )
        prev2 = row(103.0, 102.0, 101.0, "positive", 45.0)
        sig, reason = S._step_reversal_exit(
            "LONG", row(101.5, 102.5, 101.0, "positive", 44.0), prev2, state,
            profit_arm_sigma=2.0, profit_giveback_sigma=1.25,
        )
        self.assertEqual(sig, "BUYCLOSE")
        self.assertIn("Profit Guard", reason)

        short_state = {"entry_price": 100.0, "entry_dev": 1.0, "entry_degree": -40.0}
        prev_short = row(100.0, 100.0, 101.0, "negative", -40.0)
        self.assertIsNone(
            S._step_reversal_exit(
                "SHORT", row(97.0, 98.0, 99.0, "negative", -45.0), prev_short, short_state,
                profit_arm_sigma=2.0, profit_giveback_sigma=1.25,
            )[0]
        )
        prev_short2 = row(97.0, 98.0, 99.0, "negative", -45.0)
        sig_s, reason_s = S._step_reversal_exit(
            "SHORT", row(98.5, 97.5, 99.0, "negative", -44.0), prev_short2, short_state,
            profit_arm_sigma=2.0, profit_giveback_sigma=1.25,
        )
        self.assertEqual(sig_s, "SELLCLOSE")
        self.assertIn("Profit Guard", reason_s)

    def test_heikin_ashi_conversion(self):
        from trading.services.heikin_ashi import to_heikin_ashi

    def test_heikin_ashi_conversion(self):
        from trading.services.heikin_ashi import to_heikin_ashi

        idx = pd.date_range("2026-01-01", periods=4, freq="5min", tz="UTC")
        df = pd.DataFrame({
            "open": [10.0, 12.0, 14.0, 16.0],
            "high": [13.0, 15.0, 17.0, 19.0],
            "low": [9.0, 11.0, 13.0, 15.0],
            "close": [12.0, 14.0, 16.0, 18.0],
            "volume": [1.0] * 4,
        }, index=idx)
        ha = to_heikin_ashi(df)
        self.assertAlmostEqual(ha["close"].iloc[0], (10.0 + 13.0 + 9.0 + 12.0) / 4.0)
        self.assertAlmostEqual(ha["open"].iloc[0], (10.0 + 12.0) / 2.0)
        for i in range(1, 4):
            self.assertAlmostEqual(
                ha["close"].iloc[i],
                (df["open"].iloc[i] + df["high"].iloc[i] + df["low"].iloc[i] + df["close"].iloc[i]) / 4.0,
            )
            self.assertAlmostEqual(ha["open"].iloc[i], (ha["open"].iloc[i - 1] + ha["close"].iloc[i - 1]) / 2.0)
            self.assertAlmostEqual(ha["high"].iloc[i], max(df["high"].iloc[i], ha["open"].iloc[i], ha["close"].iloc[i]))
            self.assertAlmostEqual(ha["low"].iloc[i], min(df["low"].iloc[i], ha["open"].iloc[i], ha["close"].iloc[i]))


class LayeredExecutionTests(TestCase):
    def test_paper_demo_and_live_run_together(self):
        from trading.services.binance_service import BinanceService

        acct = TradingAccount(name="dual", environment="DEMO", market="futures", leverage=5)
        acct.demo_api_key = "DEMOKEY12345"
        acct.set_demo_api_secret("DEMOSECRET")
        acct.live_api_key = "LIVEKEY12345"
        acct.set_live_api_secret("LIVESECRET")
        acct.save()
        self.assertTrue(acct.has_demo_credentials)
        self.assertTrue(acct.has_live_credentials)

        bot = BotConfig.objects.create(
            account=acct, name="dual BTC", symbol="BTCUSDT", interval="15m",
            strategy_type="ema", mode="PAPER", mirror_to_demo=True, execute_live=True,
            initial_capital=Decimal("1000.00"), current_cash=Decimal("1000.00"),
            order_amount_usdt=Decimal("50.00"), fee_pct=Decimal("0.0010"), is_active=True,
        )

        demo_client = MagicMock()
        demo_client.is_authenticated = True
        demo_client.is_demo = True
        demo_client.round_quantity.side_effect = lambda sym, qty: Decimal("0.001")
        demo_client.validate_futures_order.return_value = (True, "")
        demo_client.place_market_order.return_value = {"orderId": 111}

        live_client = MagicMock()
        live_client.is_authenticated = True
        live_client.is_demo = False
        live_client.round_quantity.side_effect = lambda sym, qty: Decimal("0.001")
        live_client.validate_futures_order.return_value = (True, "")
        live_client.place_market_order.return_value = {"orderId": 222}

        def fake_env_client(_acct, env):
            return demo_client if env == "DEMO" else live_client

        t1 = datetime(2026, 11, 25, 10, 0, tzinfo=dt_tz.utc)
        with patch.object(BinanceService, "for_account_env", side_effect=fake_env_client):
            res = ExecutionService.process_signal(
                bot,
                {"signal": "BUY", "timestamp": t1, "price": 50000.0, "fast_ema": 50100.0, "slow_ema": 50000.0},
            )

        self.assertTrue(res["executed"])
        trade = Trade.objects.get(bot_config=bot, status="OPEN")
        self.assertIn("Paper", trade.notes)
        self.assertIn("Demo #111", trade.notes)
        self.assertIn("Binance #222", trade.notes)
        self.assertEqual(demo_client.place_market_order.call_count, 1)
        self.assertEqual(live_client.place_market_order.call_count, 1)

    def test_live_and_demo_both_ticked_run_together(self):
        """Mode LIVE + Demo ticked should still mirror to demo too."""
        from trading.services.binance_service import BinanceService

        acct = TradingAccount(name="dual2", environment="DEMO", market="futures", leverage=5)
        acct.demo_api_key = "DEMOKEY12345"
        acct.set_demo_api_secret("DEMOSECRET")
        acct.live_api_key = "LIVEKEY12345"
        acct.set_live_api_secret("LIVESECRET")
        acct.save()
        bot = BotConfig.objects.create(
            account=acct, name="dual2 BTC", symbol="BTCUSDT", interval="15m",
            strategy_type="ema", mode="LIVE", mirror_to_demo=True, execute_live=True,
            initial_capital=Decimal("1000.00"), current_cash=Decimal("1000.00"),
            order_amount_usdt=Decimal("15.00"), fee_pct=Decimal("0.0010"), is_active=True,
        )

        live_client = MagicMock()
        live_client.is_authenticated = True
        live_client.is_demo = False
        live_client.round_quantity.side_effect = lambda sym, qty: Decimal("0.001")
        live_client.validate_futures_order.return_value = (True, "")
        live_client.place_market_order.return_value = {"orderId": 333}

        demo_client = MagicMock()
        demo_client.is_authenticated = True
        demo_client.is_demo = True
        demo_client.round_quantity.side_effect = lambda sym, qty: Decimal("0.001")
        demo_client.validate_futures_order.return_value = (True, "")
        demo_client.place_market_order.return_value = {"orderId": 111}

        def fake_env_client(_acct, env):
            return demo_client if env == "DEMO" else live_client

        t1 = datetime(2026, 11, 25, 10, 0, tzinfo=dt_tz.utc)
        with patch.object(BinanceService, "for_account_env", side_effect=fake_env_client):
            res = ExecutionService.process_signal(
                bot,
                {"signal": "BUY", "timestamp": t1, "price": 50000.0, "fast_ema": 50100.0, "slow_ema": 50000.0},
                binance=live_client,
            )
        self.assertTrue(res["executed"])
        trade = Trade.objects.get(bot_config=bot, status="OPEN")
        self.assertIn("Binance #333", trade.notes)
        self.assertIn("Demo #111", trade.notes)
