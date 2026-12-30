"""Tests for winning open-position screenshot alerts."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from trading.models import BotConfig, Trade, TradingAccount, WinningPositionAlert
from trading.services.position_alerts import send_winning_position_alerts

PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-image"


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EMAIL_HOST="smtp.example.com",
    WINNING_ALERT_RECIPIENTS=["alerts@example.com"],
    SCREENSHOT_BASE_URL="http://127.0.0.1:15500",
)
class WinningPositionAlertTests(TestCase):
    def setUp(self):
        mail.outbox = []
        self.account = TradingAccount.objects.create(name="Alert Desk")
        self.bot = BotConfig.objects.create(
            name="stddev bot",
            account=self.account,
            symbol="SOXLUSDT",
            interval="15m",
            strategy_type="stddev",
            initial_capital=Decimal("10000"),
            current_cash=Decimal("10000"),
        )

    def _trade(self, *, hours_old=2, side="LONG", entry="100", qty="1"):
        return Trade.objects.create(
            bot_config=self.bot,
            symbol=self.bot.symbol,
            status="OPEN",
            side=side,
            entry_time=timezone.now() - timedelta(hours=hours_old),
            entry_price=Decimal(entry),
            quantity=Decimal(qty),
            cost=Decimal(entry) * Decimal(qty),
        )

    @patch("trading.services.position_alerts.capture_position_screenshot", return_value=PNG_BYTES)
    @patch("trading.services.position_alerts._current_price", return_value=110.0)
    def test_sends_once_for_winning_trade_older_than_one_hour(self, _price, _shot):
        trade = self._trade()

        result = send_winning_position_alerts()

        self.assertEqual(result["sent"], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("SOXLUSDT", mail.outbox[0].subject)
        self.assertEqual(len(mail.outbox[0].attachments), 1)
        self.assertTrue(WinningPositionAlert.objects.filter(trade=trade).exists())

        # A second scan must not email the same trade again.
        again = send_winning_position_alerts()
        self.assertEqual(again["sent"], 0)
        self.assertEqual(len(mail.outbox), 1)

    @patch("trading.services.position_alerts.capture_position_screenshot", return_value=PNG_BYTES)
    @patch("trading.services.position_alerts._current_price", return_value=110.0)
    def test_skips_trade_younger_than_one_hour(self, _price, _shot):
        self._trade(hours_old=0.5)

        result = send_winning_position_alerts()

        self.assertEqual(result["sent"], 0)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(WinningPositionAlert.objects.exists())

    @patch("trading.services.position_alerts.capture_position_screenshot", return_value=PNG_BYTES)
    @patch("trading.services.position_alerts._current_price", return_value=90.0)
    def test_skips_losing_trade(self, _price, _shot):
        self._trade(hours_old=2, side="LONG", entry="100")

        result = send_winning_position_alerts()

        self.assertEqual(result["sent"], 0)
        self.assertEqual(len(mail.outbox), 0)

    @patch("trading.services.position_alerts.capture_position_screenshot", return_value=PNG_BYTES)
    @patch("trading.services.position_alerts._current_price", return_value=90.0)
    def test_short_trade_profits_when_price_falls(self, _price, _shot):
        trade = self._trade(hours_old=2, side="SHORT", entry="100")

        result = send_winning_position_alerts()

        self.assertEqual(result["sent"], 1)
        self.assertTrue(WinningPositionAlert.objects.filter(trade=trade).exists())
