"""Tests for the 3-hour strategy report email."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from trading.models import BotConfig, SignalLog, Trade, TradingAccount
from trading.services.strategy_report import (
    STRATEGY_DEFS,
    build_and_send_report,
    collect_snapshot,
    grade_for_pct,
)


class GradeTests(TestCase):
    def test_grade_boundaries(self):
        self.assertEqual(grade_for_pct(2.0), "A")
        self.assertEqual(grade_for_pct(1.0), "B")
        self.assertEqual(grade_for_pct(0.01), "C")
        self.assertEqual(grade_for_pct(0.0), "D")
        self.assertEqual(grade_for_pct(-1.5), "D")
        self.assertEqual(grade_for_pct(None), "–")


class StrategyReportTests(TestCase):
    def setUp(self):
        Trade.objects.all().delete()
        SignalLog.objects.all().delete()
        BotConfig.objects.all().delete()
        TradingAccount.objects.all().delete()
        self.account = TradingAccount.objects.create(name="Report Desk")
        now = timezone.now()
        for idx, (key, _label, _slug, marker) in enumerate(STRATEGY_DEFS):
            bot = BotConfig.objects.create(
                name=f"{key} bot",
                account=self.account,
                symbol=f"SYM{idx}USDT",
                interval="15m",
                strategy_type=key,
                initial_capital=Decimal("10000"),
                current_cash=Decimal("10000"),
            )
            Trade.objects.create(
                bot_config=bot,
                symbol=bot.symbol,
                status="OPEN",
                side="LONG",
                entry_time=now - timedelta(hours=1),
                entry_price=Decimal("100"),
                quantity=Decimal("1"),
                cost=Decimal("100"),
                stop_price=Decimal("97"),
                notes=f"Auto LONG BUY (Paper) {marker} | test entry | Vol stop $97",
            )
            Trade.objects.create(
                bot_config=bot,
                symbol=bot.symbol,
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
                notes=f"Auto LONG BUY (Paper) {marker}\n[WIN | $+2.00] Auto LONG CLOSE",
            )

    @patch("trading.services.strategy_report._current_price", return_value=101.0)
    def test_snapshot_contains_positions_and_grades(self, _price):
        snapshot = collect_snapshot()
        self.assertEqual(len(snapshot["strategies"]), 3)
        for strat in snapshot["strategies"]:
            self.assertEqual(len(strat["open"]), 1)
            self.assertEqual(len(strat["closed"]), 1)
            self.assertEqual(strat["open"][0]["grade"], "B")  # +1%
            self.assertEqual(strat["closed"][0]["grade"], "A")  # +2%
            self.assertIn("test entry", strat["open"][0]["entry_reason"])

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        EMAIL_HOST="smtp.test",
        DEFAULT_FROM_EMAIL="reports@test.local",
        STRATEGY_REPORT_RECIPIENTS=["ops@test.local"],
    )
    @patch("trading.services.strategy_report.analyze_with_ai")
    @patch("trading.services.strategy_report._current_price", return_value=101.0)
    def test_email_contains_report_and_ai_review(self, _price, analyze):
        analyze.return_value = {
            "error": None,
            "model": "test-model",
            "analysis": {
                key: {
                    "diagnosis": f"{key} diagnosis",
                    "mistakes": ["mistake"],
                    "improvements": ["improvement"],
                }
                for key, _label, _slug, _marker in STRATEGY_DEFS
            },
        }
        result = build_and_send_report()
        self.assertTrue(result["sent"])
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertIn("3-hour strategy report", message.subject)
        self.assertEqual(message.to, ["ops@test.local"])
        self.assertIn("Standard Deviation Regression", message.body)
        self.assertIn("Renko + HTF VWAP", message.body)
        self.assertIn("Multi-Timeframe Trend", message.body)
        self.assertIn("AI review", message.body)
        self.assertIn("mistake", message.body)
        html = message.alternatives[0][0]
        self.assertIn("AI review", html)
        self.assertIn("Open positions", html)

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        EMAIL_HOST="",
        STRATEGY_REPORT_RECIPIENTS=[],
    )
    def test_skips_when_email_not_configured(self):
        result = build_and_send_report()
        self.assertFalse(result["sent"])
        self.assertEqual(len(mail.outbox), 0)
