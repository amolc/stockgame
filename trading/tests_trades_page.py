"""Tests for the public winning-trades page."""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from trading.models import BotConfig, Trade, TradingAccount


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

    def test_renders_strategy_link_and_sparkline(self):
        resp = self.client.get(reverse("trading:trades"))
        self.assertContains(resp, "/strategies/stddev/SOXLUSDT/")
        self.assertContains(resp, "<svg")
