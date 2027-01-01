"""Tests for the public winning-trades page."""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from trading.models import BotConfig, SignalLog, Trade, TradingAccount


class WinningTradesPageTests(TestCase):
    def setUp(self):
        self.account = TradingAccount.objects.create(name="Wins Desk")
        self.bot = BotConfig.objects.create(
            name="stddev bot",
            account=self.account,
            symbol="SOXLUSDT",
            interval="15m",
            strategy_type="stddev",
            initial_capital=Decimal("10000"),
            current_cash=Decimal("10000"),
        )
        now = timezone.now()

        def make(symbol, pnl_pct, pnl):
            Trade.objects.create(
                bot_config=self.bot,
                symbol=symbol,
                status="CLOSED",
                side="LONG",
                entry_time=now - timedelta(hours=2),
                entry_price=Decimal("100"),
                quantity=Decimal("1"),
                cost=Decimal("100"),
                exit_time=now - timedelta(hours=1),
                exit_price=Decimal("100") + Decimal(pnl),
                net_revenue=Decimal("100") + Decimal(pnl),
                pnl=Decimal(pnl),
                pnl_pct=Decimal(pnl_pct),
                is_win=True,
            )

        make("SOXLUSDT", "2.00", "2")
        make("SLOWUSDT", "0.50", "0.5")

    def test_lists_only_trades_above_one_percent(self):
        resp = self.client.get(reverse("trading:trades"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Winning trades")
        self.assertContains(resp, "SOXLUSDT")
        self.assertNotContains(resp, "SLOWUSDT")

    def test_renders_article_link_and_sparkline(self):
        resp = self.client.get(reverse("trading:trades"))
        self.assertContains(resp, "/articles/trades/")
        self.assertContains(resp, "<svg")

    def test_trade_article_url_helper(self):
        from trading.views import _trade_article_url

        trade = Trade.objects.filter(symbol="SOXLUSDT").first()
        self.assertEqual(
            _trade_article_url(trade),
            f"/articles/trades/{trade.id}/SOXL/LONG/",
        )

    def test_sitemap_includes_trade_articles(self):
        trade = Trade.objects.filter(symbol="SOXLUSDT").first()
        resp = self.client.get("/sitemap.xml")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f"/articles/trades/{trade.id}/SOXL/LONG/")
        self.assertContains(resp, "<lastmod>")

    def test_indexnow_key_file(self):
        from django.test import override_settings

        with override_settings(INDEXNOW_KEY="abc123"):
            resp = self.client.get("/abc123.txt")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.content.decode(), "abc123")
            self.assertEqual(self.client.get("/wrong.txt").status_code, 404)

    def test_trade_article_has_seo_content(self):
        trade = Trade.objects.filter(symbol="SOXLUSDT").first()
        resp = self.client.get(
            reverse("trading:trade_article", args=[trade.id, "SOXL", "LONG"])
        )
        self.assertContains(resp, "price outlook and key levels")
        self.assertContains(resp, "FAQPage")
        self.assertContains(resp, "BreadcrumbList")

    def test_trade_article_page(self):
        trade = Trade.objects.filter(symbol="SOXLUSDT").first()
        resp = self.client.get(
            reverse("trading:trade_article", args=[trade.id, "SOXL", "LONG"])
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Trade breakdown")
        self.assertContains(resp, "/strategies/stddev/SOXLUSDT/")
        self.assertContains(resp, "trade-chart-host")


class TradeChartApiTests(TestCase):
    def setUp(self):
        import pandas as pd
        from unittest.mock import patch
        from django.utils import timezone

        self.account = TradingAccount.objects.create(name="Chart Desk")
        self.bot = BotConfig.objects.create(
            name="renko bot",
            account=self.account,
            symbol="BTCUSDT",
            interval="15m",
            strategy_type="renko",
            initial_capital=Decimal("10000"),
            current_cash=Decimal("10000"),
        )
        now = timezone.now()
        self.trade = Trade.objects.create(
            bot_config=self.bot,
            symbol="BTCUSDT",
            status="CLOSED",
            side="LONG",
            entry_time=now - timedelta(hours=2),
            entry_price=Decimal("100"),
            quantity=Decimal("1"),
            cost=Decimal("100"),
            exit_time=now - timedelta(hours=1),
            exit_price=Decimal("102"),
            net_revenue=Decimal("102"),
            pnl=Decimal("2"),
            pnl_pct=Decimal("2.0"),
            is_win=True,
        )
        SignalLog.objects.create(
            bot_config=self.bot,
            timestamp=now,
            symbol="BTCUSDT",
            signal_type="HOLD",
            price=Decimal("100"),
            details={"renko_brick_size": 0.5},
        )
        idx = pd.date_range(end=now, periods=100, freq="15min", tz="UTC")
        self.df = pd.DataFrame({
            "open": [100 + i * 0.05 for i in range(100)],
            "high": [101 + i * 0.05 for i in range(100)],
            "low": [99 + i * 0.05 for i in range(100)],
            "close": [100.5 + i * 0.05 for i in range(100)],
            "volume": [1.0] * 100,
        }, index=idx)
        self.patcher = patch("trading.views.BinanceService")
        self.mock_client = self.patcher.start()
        self.mock_client.return_value.fetch_klines_history.return_value = self.df
        self.addCleanup(self.patcher.stop)

    def test_returns_candles_and_markers(self):
        resp = self.client.get(f"/api/trades/{self.trade.id}/chart/")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertGreater(len(data["candles"]), 2)
        self.assertEqual(len(data["markers"]), 2)


class OpenTradesPageTests(TestCase):
    def setUp(self):
        from unittest.mock import patch

        self.account = TradingAccount.objects.create(name="Open Desk")
        self.bot = BotConfig.objects.create(
            name="stddev bot",
            account=self.account,
            symbol="NVDAUSDT",
            interval="15m",
            strategy_type="stddev",
            initial_capital=Decimal("10000"),
            current_cash=Decimal("10000"),
        )
        now = timezone.now()
        Trade.objects.create(
            bot_config=self.bot,
            symbol="NVDAUSDT",
            status="OPEN",
            side="SHORT",
            entry_time=now - timedelta(minutes=45),
            entry_price=Decimal("100"),
            quantity=Decimal("1"),
            cost=Decimal("100"),
            stop_price=Decimal("102"),
        )
        Trade.objects.create(
            bot_config=self.bot,
            symbol="CLOSEDUSDT",
            status="CLOSED",
            side="LONG",
            entry_time=now - timedelta(hours=2),
            entry_price=Decimal("100"),
            quantity=Decimal("1"),
            cost=Decimal("100"),
            exit_time=now - timedelta(hours=1),
            exit_price=Decimal("102"),
            net_revenue=Decimal("102"),
            pnl=Decimal("2"),
            pnl_pct=Decimal("2.0"),
            is_win=True,
        )
        self.patcher = patch("trading.views._open_trade_price", return_value=99.0)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_lists_only_open_trades(self):
        resp = self.client.get(reverse("trading:open_trades"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Open trades")
        self.assertContains(resp, "NVDAUSDT")
        self.assertNotContains(resp, "CLOSEDUSDT")
        self.assertContains(resp, "+1.00%")
        self.assertContains(resp, "trade-chart-host")

    def test_open_card_links_to_trade_article(self):
        trade = Trade.objects.get(status="OPEN", symbol="NVDAUSDT")
        resp = self.client.get(reverse("trading:open_trades"))
        self.assertContains(resp, f"/articles/trades/{trade.id}/NVDA/SHORT/")

    def test_open_trade_article_page(self):
        trade = Trade.objects.get(status="OPEN", symbol="NVDAUSDT")
        resp = self.client.get(
            reverse("trading:trade_article", args=[trade.id, "NVDA", "SHORT"])
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "OPEN")
        self.assertContains(resp, "Unrealized")
        self.assertContains(resp, "win/loss zones")
        self.assertContains(resp, "Copy link")
