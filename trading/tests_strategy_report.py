"""Tests for the 3-hour strategy report email."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from trading.models import AIAnalysisLog, BotConfig, SignalLog, Trade, TradingAccount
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
    @patch("trading.services.strategy_codegen.evolve_logic")
    @patch("trading.services.strategy_report.apply_improvements")
    @patch("trading.services.strategy_report.analyze_with_ai")
    @patch("trading.services.strategy_report._current_price", return_value=101.0)
    def test_email_contains_report_and_ai_review(self, _price, analyze, apply_improvements, evolve_logic):
        evolve_logic.return_value = [
            {
                "strategy": "renko",
                "version": 2,
                "reason": "allow a second entry after a brick flip",
                "before": {"trades": 5, "win_rate": 40.0, "net": 1.0, "drawdown": 0.5},
                "after": {"trades": 6, "win_rate": 50.0, "net": 4.0, "drawdown": 0.5},
            }
        ]
        apply_improvements.return_value = [
            {
                "strategy": "multi_timeframe",
                "symbol": "SYM2USDT",
                "changes": {"sl_atr_mult": 3.0},
                "old_params": {"sl_atr_mult": 2.0},
                "before": {"trades": 5, "win_rate": 40.0, "net": 1.0, "drawdown": 0.5},
                "after": {"trades": 5, "win_rate": 45.0, "net": 2.0, "drawdown": 0.5},
                "reason": "better stop",
            }
        ]
        analyze.return_value = {
            "error": None,
            "model": "test-model",
            "analysis": {
                key: {
                    "diagnosis": f"{key} diagnosis",
                    "mistakes": ["mistake"],
                    "improvements": ["improvement"],
                    "counterfactual": "a better entry",
                    "logic_change_needed": False,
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
        self.assertIn("Ai Standard Deviation Regression", message.body)
        self.assertIn("Ai Renko + HTF VWAP", message.body)
        self.assertIn("Ai Multi-Timeframe Trend", message.body)
        self.assertIn("AI review", message.body)
        self.assertIn("mistake", message.body)
        self.assertIn("AI improvements applied", message.body)
        self.assertIn("sl_atr_mult 2.0->3.0", message.body)
        self.assertIn("AI logic developments", message.body)
        self.assertIn("allow a second entry", message.body)
        html = message.alternatives[0][0]
        self.assertIn("AI review", html)
        self.assertIn("AI improvements applied", html)
        self.assertIn("AI logic developments", html)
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


class ApplyImprovementTests(TestCase):
    def setUp(self):
        Trade.objects.all().delete()
        SignalLog.objects.all().delete()
        BotConfig.objects.all().delete()
        TradingAccount.objects.all().delete()
        self.account = TradingAccount.objects.create(name="Improve Desk")
        self.bot = BotConfig.objects.create(
            name="mtf bot",
            account=self.account,
            symbol="SYM0USDT",
            interval="15m",
            strategy_type="multi_timeframe",
            strategy_params={"sl_atr_mult": 2.0},
            initial_capital=Decimal("10000"),
            current_cash=Decimal("10000"),
            is_active=True,
        )

    @patch("trading.services.strategy_report._run_strategy")
    @patch("trading.services.strategy_report._history")
    @patch("trading.services.strategy_report._current_price", return_value=100.0)
    def test_only_applies_holdout_improvements(self, _price, history, run):
        import numpy as np
        import pandas as pd

        idx = pd.date_range("2026-01-01", periods=3200, freq="15min", tz="UTC")
        history.return_value = pd.DataFrame(
            {
                "open": np.full(3200, 100.0),
                "high": np.full(3200, 101.0),
                "low": np.full(3200, 99.0),
                "close": np.full(3200, 100.0),
                "volume": np.full(3200, 10.0),
            },
            index=idx,
        )

        def fake_run(key, df, bot, params):
            net = 10.0 if params.get("sl_atr_mult") == 3.0 else 5.0
            return {
                "summary": {
                    "total_trades": 12,
                    "win_rate": 50.0 if net == 10.0 else 45.0,
                    "net_pnl": net,
                    "max_drawdown": 1.0,
                }
            }

        run.side_effect = fake_run
        from trading.services.strategy_report import apply_improvements, collect_snapshot

        snapshot = collect_snapshot()
        ai = {
            "model": "test",
            "error": None,
            "analysis": {
                "multi_timeframe": {
                    "diagnosis": "wider stop",
                    "counterfactual": "hold longer",
                    "suggested_changes": {"sl_atr_mult": 3.0},
                }
            },
        }
        applied = apply_improvements(snapshot, ai)
        self.assertEqual(len(applied), 1)
        self.bot.refresh_from_db()
        self.assertEqual(float(self.bot.strategy_params["sl_atr_mult"]), 3.0)
        self.assertEqual(AIAnalysisLog.objects.filter(bot_config=self.bot, improved=True).count(), 1)


class CodePrivacyTests(TestCase):
    def test_public_summary_strips_code_fences_and_definitions(self):
        from trading.services.strategy_report import public_summary

        text = "```python\ndef secret_logic(x):\n    return x\n```\nAdded a volatility filter and widened the trail."
        summary = public_summary(text)
        self.assertNotIn("def ", summary)
        self.assertNotIn("```", summary)
        self.assertIn("Added a volatility filter", summary)

    def test_render_text_never_contains_generated_code(self):
        from trading.services.strategy_report import render_text

        snapshot = {
            "generated_at": timezone.now(),
            "window_hours": 3,
            "context_days": 7,
            "strategies": [
                {
                    "key": "renko",
                    "label": "Renko",
                    "open": [],
                    "closed": [],
                    "closed_stats": {"count": 0, "wins": 0, "losses": 0, "win_rate": 0.0, "net_pnl": 0.0, "grades": {}},
                    "recent": [],
                    "recent_stats": {"count": 0, "win_rate": 0.0, "net_pnl": 0.0, "profit_factor": 0.0, "grades": {}},
                }
            ],
        }
        ai = {
            "error": None,
            "analysis": {
                "renko": {
                    "diagnosis": "```python\ndef bad(): pass\n```The filter was too strict.",
                    "improvements": ["import os\nAdd an ADX gate"],
                }
            },
        }
        logic = [
            {
                "strategy": "renko",
                "applied": True,
                "version": 1,
                "reason": "```python\ndef secret(): pass\n```Tightened the brick entry rule.",
                "before": {"net": -10.0, "win_rate": 30.0},
                "after": {"net": 5.0, "win_rate": 40.0},
            }
        ]
        body = render_text(snapshot, ai, [], logic)
        self.assertNotIn("def secret", body)
        self.assertNotIn("def bad", body)
        self.assertNotIn("import os", body)
        self.assertIn("Tightened the brick entry rule", body)
