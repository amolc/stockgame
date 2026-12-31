"""Tests for trade-close summary emails."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from trading.models import BotConfig, Trade, TradingAccount
from trading.services.trade_close_alerts import send_trade_close_emails, send_trade_open_emails

PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-image"


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EMAIL_HOST="smtp.example.com",
    TRADE_CLOSE_RECIPIENTS=["alerts@example.com"],
    PUBLIC_SITE_URL="https://www.quantbots.co",
    SCREENSHOT_BASE_URL="https://www.quantbots.co",
)
class TradeCloseEmailTests(TestCase):
    def setUp(self):
        mail.outbox = []
        self.account = TradingAccount.objects.create(name="Close Desk")
        self.bot = BotConfig.objects.create(
            name="stddev bot",
            account=self.account,
            symbol="TQQQUSDT",
            interval="15m",
            strategy_type="stddev",
            initial_capital=Decimal("10000"),
            current_cash=Decimal("10000"),
        )

    def _closed_trade(self, **overrides):
        now = timezone.now()
        data = dict(
            bot_config=self.bot,
            symbol=self.bot.symbol,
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
            notes="StdDev Long Profit Guard",
        )
        data.update(overrides)
        return Trade.objects.create(**data)

    @patch(
        "trading.services.trade_close_alerts.capture_position_screenshot",
        return_value=PNG_BYTES,
    )
    def test_sends_chart_email_once_per_closed_trade(self, _shot):
        trade = self._closed_trade()

        result = send_trade_close_emails()

        self.assertEqual(result["sent"], 1)
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertIn("Trade Closed", msg.subject)
        self.assertIn("TQQQUSDT", msg.subject)
        self.assertIn("Quant Team", msg.from_email)
        self.assertEqual(len(msg.attachments), 1)
        self.assertIn("https://www.quantbots.co/strategies/stddev/TQQQUSDT/", msg.alternatives[0][0])

        trade.refresh_from_db()
        self.assertIsNotNone(trade.close_email_sent_at)

        again = send_trade_close_emails()
        self.assertEqual(again["sent"], 0)
        self.assertEqual(len(mail.outbox), 1)

    @patch(
        "trading.services.trade_close_alerts.capture_position_screenshot",
        return_value=PNG_BYTES,
    )
    def test_skips_existing_closed_trades_already_marked(self, _shot):
        self._closed_trade(close_email_sent_at=timezone.now())

        result = send_trade_close_emails()

        self.assertEqual(result["sent"], 0)
        self.assertEqual(len(mail.outbox), 0)

    @patch(
        "trading.services.trade_close_alerts.capture_position_screenshot",
        return_value=PNG_BYTES,
    )
    def test_short_loss_trade_still_emails(self, _shot):
        self._closed_trade(
            side="SHORT",
            exit_price=Decimal("101"),
            pnl=Decimal("-1"),
            pnl_pct=Decimal("-1.0"),
            is_win=False,
        )

        result = send_trade_close_emails()

        self.assertEqual(result["sent"], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("LOSS", mail.outbox[0].alternatives[0][0])

    def _open_trade(self, **overrides):
        now = timezone.now()
        data = dict(
            bot_config=self.bot,
            symbol=self.bot.symbol,
            status="OPEN",
            side="SHORT",
            entry_time=now - timedelta(minutes=5),
            entry_price=Decimal("100"),
            quantity=Decimal("1"),
            cost=Decimal("100"),
            stop_price=Decimal("102"),
            target_price=Decimal("98"),
            notes="StdDev SELL (VWAP Cross)",
        )
        data.update(overrides)
        return Trade.objects.create(**data)

    @patch(
        "trading.services.trade_close_alerts.capture_position_screenshot",
        return_value=PNG_BYTES,
    )
    def test_sends_open_email_once_per_new_trade(self, _shot):
        trade = self._open_trade()

        result = send_trade_open_emails()

        self.assertEqual(result["sent"], 1)
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertIn("Trade Opened", msg.subject)
        self.assertIn("TQQQUSDT", msg.subject)
        self.assertIn("Quant Team", msg.from_email)
        self.assertEqual(len(msg.attachments), 1)
        self.assertIn("https://www.quantbots.co/strategies/stddev/TQQQUSDT/", msg.alternatives[0][0])

        trade.refresh_from_db()
        self.assertIsNotNone(trade.entry_email_sent_at)

        again = send_trade_open_emails()
        self.assertEqual(again["sent"], 0)
        self.assertEqual(len(mail.outbox), 1)

    @patch(
        "trading.services.trade_close_alerts.capture_position_screenshot",
        return_value=PNG_BYTES,
    )
    def test_skips_trade_already_marked_as_opened(self, _shot):
        self._open_trade(entry_email_sent_at=timezone.now())

        result = send_trade_open_emails()

        self.assertEqual(result["sent"], 0)
        self.assertEqual(len(mail.outbox), 0)

