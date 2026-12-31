from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from trading.models import BotConfig, ContactInquiry, Strategy, Trade, TradingAccount

User = get_user_model()


class SuperAdminAccessTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(
            "root", "root@example.com", "pass12345"
        )
        self.member = User.objects.create_user(
            "member", "member@example.com", "pass12345"
        )

    def test_dashboard_redirects_anonymous_to_login(self):
        resp = self.client.get(reverse("superadmin:dashboard"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("superadmin:login"), resp.url)

    def test_non_staff_user_gets_403(self):
        self.client.force_login(self.member)
        resp = self.client.get(reverse("superadmin:dashboard"))
        self.assertEqual(resp.status_code, 403)

    def test_superuser_can_open_dashboard(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("superadmin:dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Dashboard")

    def test_login_accepts_staff_and_rejects_members(self):
        resp = self.client.post(
            reverse("superadmin:login"),
            {"username": "root", "password": "pass12345"},
        )
        self.assertRedirects(resp, reverse("superadmin:dashboard"))

        self.client.logout()
        resp = self.client.post(
            reverse("superadmin:login"),
            {"username": "member", "password": "pass12345"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "does not have Super Admin access")
        self.assertNotIn("_auth_user_id", self.client.session)

class SuperAdminUserCrudTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            "admin", "admin@example.com", "pass12345"
        )
        self.client.force_login(self.admin)

    def test_create_user(self):
        resp = self.client.post(
            reverse("superadmin:user_create"),
            {
                "username": "newstaff",
                "email": "new@example.com",
                "first_name": "New",
                "last_name": "Staff",
                "password1": "StrongPass123",
                "password2": "StrongPass123",
                "is_active": "on",
                "is_staff": "on",
            },
        )
        self.assertRedirects(resp, reverse("superadmin:users"))
        user = User.objects.get(username="newstaff")
        self.assertTrue(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.check_password("StrongPass123"))

    def test_edit_user_and_reset_password(self):
        target = User.objects.create_user("target", "t@example.com", "oldpass123")
        resp = self.client.post(
            reverse("superadmin:user_edit", args=[target.id]),
            {
                "username": "target",
                "email": "changed@example.com",
                "first_name": "",
                "last_name": "",
                "is_active": "on",
                "is_staff": "on",
                "new_password1": "BrandNewPass123",
                "new_password2": "BrandNewPass123",
            },
        )
        self.assertRedirects(resp, reverse("superadmin:users"))
        target.refresh_from_db()
        self.assertEqual(target.email, "changed@example.com")
        self.assertTrue(target.is_staff)
        self.assertTrue(target.check_password("BrandNewPass123"))

    def test_cannot_delete_self(self):
        resp = self.client.post(
            reverse("superadmin:user_delete", args=[self.admin.id])
        )
        self.assertRedirects(resp, reverse("superadmin:users"))
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_delete_other_user(self):
        target = User.objects.create_user("delete-me", "d@example.com", "pass12345")
        resp = self.client.post(
            reverse("superadmin:user_delete", args=[target.id])
        )
        self.assertRedirects(resp, reverse("superadmin:users"))
        self.assertFalse(User.objects.filter(pk=target.pk).exists())

    def test_cannot_remove_own_staff_flag(self):
        resp = self.client.post(
            reverse("superadmin:user_edit", args=[self.admin.id]),
            {
                "username": "admin",
                "email": "admin@example.com",
                "first_name": "",
                "last_name": "",
                "is_active": "on",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "cannot remove your own")
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_superuser)


class SuperAdminStrategyCrudTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            "sadmin", "s@example.com", "pass12345"
        )
        self.client.force_login(self.admin)

    def test_create_strategy(self):
        resp = self.client.post(
            reverse("superadmin:strategy_create"),
            {
                "slug": "my-strategy",
                "name": "My Strategy",
                "short_name": "Mine",
                "tagline": "A test",
                "timeframe": "5m",
                "icon": "fa-flask",
                "accent": "#22d3ee",
                "description": "Desc",
                "strategy_types": '["stddev"]',
                "indicators": '["VWAP"]',
                "entry_long": "[]",
                "entry_short": "[]",
                "exits": "[]",
                "risk": "[]",
                "params": "[]",
                "is_active": "on",
            },
        )
        self.assertRedirects(resp, reverse("superadmin:strategies"))
        strategy = Strategy.objects.get(slug="my-strategy")
        self.assertEqual(strategy.strategy_types, ["stddev"])
        self.assertEqual(strategy.indicators, ["VWAP"])

    def test_edit_and_delete_strategy(self):
        strategy = Strategy.objects.create(slug="temp", name="Temp")
        resp = self.client.post(
            reverse("superadmin:strategy_edit", args=[strategy.id]),
            {
                "slug": "temp",
                "name": "Temp Updated",
                "strategy_types": "[]",
                "indicators": "[]",
                "entry_long": "[]",
                "entry_short": "[]",
                "exits": "[]",
                "risk": "[]",
                "params": "[]",
            },
        )
        self.assertRedirects(resp, reverse("superadmin:strategies"))
        strategy.refresh_from_db()
        self.assertEqual(strategy.name, "Temp Updated")

        resp = self.client.post(
            reverse("superadmin:strategy_delete", args=[strategy.id])
        )
        self.assertRedirects(resp, reverse("superadmin:strategies"))
        self.assertFalse(Strategy.objects.filter(pk=strategy.id).exists())


class SuperAdminAccountCrudTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            "aadmin", "a@example.com", "pass12345"
        )
        self.client.force_login(self.admin)

    def test_create_account_with_encrypted_secret_and_bots(self):
        resp = self.client.post(
            reverse("superadmin:account_create"),
            {
                "name": "Desk One",
                "environment": "DEMO",
                "market": "futures",
                "leverage": "5",
                "is_active": "on",
                "is_strategy_source": "on",
                "api_key": "public-key",
                "api_secret": "super-secret",
                "seed_symbols": "on",
            },
        )
        self.assertRedirects(resp, reverse("superadmin:accounts"))
        account = TradingAccount.objects.get(name="Desk One")
        self.assertEqual(account.api_key, "public-key")
        self.assertNotEqual(account.api_secret_encrypted, "super-secret")
        self.assertEqual(account.get_api_secret(), "super-secret")
        self.assertEqual(
            BotConfig.objects.filter(account=account).count(), 6
        )

    def test_edit_blank_secret_keeps_existing(self):
        account = TradingAccount.objects.create(name="Desk Two")
        account.set_api_secret("original")
        account.save()
        resp = self.client.post(
            reverse("superadmin:account_edit", args=[account.id]),
            {
                "name": "Desk Two",
                "environment": "DEMO",
                "market": "futures",
                "leverage": "3",
                "is_active": "on",
                "api_key": "public-key",
                "api_secret": "",
            },
        )
        self.assertRedirects(resp, reverse("superadmin:accounts"))
        account.refresh_from_db()
        self.assertEqual(account.leverage, 3)
        self.assertEqual(account.get_api_secret(), "original")

    def test_delete_account(self):
        account = TradingAccount.objects.create(name="Desk Three")
        resp = self.client.post(
            reverse("superadmin:account_delete", args=[account.id])
        )
        self.assertRedirects(resp, reverse("superadmin:accounts"))
        self.assertFalse(TradingAccount.objects.filter(pk=account.id).exists())


class SuperAdminRenderTests(TestCase):
    """Smoke-test every panel page (list, form, confirm) renders."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            "render", "render@example.com", "pass12345"
        )
        self.client.force_login(self.admin)
        self.strategy = Strategy.objects.create(
            slug="render-strategy", name="Render Strategy"
        )
        self.account = TradingAccount.objects.create(name="Render Account")

    def test_all_pages_render(self):
        urls = [
            reverse("superadmin:dashboard"),
            reverse("superadmin:users"),
            reverse("superadmin:user_create"),
            reverse("superadmin:user_edit", args=[self.admin.id]),
            reverse("superadmin:user_delete", args=[self.admin.id]),
            reverse("superadmin:strategies"),
            reverse("superadmin:strategy_create"),
            reverse("superadmin:strategy_edit", args=[self.strategy.id]),
            reverse("superadmin:strategy_delete", args=[self.strategy.id]),
            reverse("superadmin:accounts"),
            reverse("superadmin:account_create"),
            reverse("superadmin:account_edit", args=[self.account.id]),
            reverse("superadmin:account_delete", args=[self.account.id]),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)


class SuperAdminInquiryTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            "inbox", "inbox@example.com", "pass12345"
        )
        self.client.force_login(self.admin)
        self.contact = ContactInquiry.objects.create(
            kind="contact",
            name="Alice",
            email="alice@example.com",
            message="Please help me set up a bot.",
        )
        self.automation = ContactInquiry.objects.create(
            kind="automation",
            name="Bob",
            email="bob@example.com",
            company="Fund Co",
            role="PM",
            aum_range="$10m-$50m",
            message="Can you automate our strategy?",
            source="/automate-your-strategy/",
        )

    def test_list_and_kind_filters(self):
        resp = self.client.get(reverse("superadmin:inquiries"))
        self.assertContains(resp, "Alice")
        self.assertContains(resp, "Bob")

        resp = self.client.get(reverse("superadmin:inquiries") + "?kind=automation")
        self.assertContains(resp, "Bob")
        self.assertNotContains(resp, "Alice")

        resp = self.client.get(reverse("superadmin:inquiries") + "?status=open")
        self.assertContains(resp, "Alice")

    def test_detail_and_toggle_handled(self):
        resp = self.client.get(
            reverse("superadmin:inquiry_detail", args=[self.automation.id])
        )
        self.assertContains(resp, "Can you automate our strategy?")
        self.assertContains(resp, "Fund Co")

        resp = self.client.post(
            reverse("superadmin:inquiry_toggle", args=[self.automation.id])
        )
        self.assertRedirects(
            resp, reverse("superadmin:inquiry_detail", args=[self.automation.id])
        )
        self.automation.refresh_from_db()
        self.assertTrue(self.automation.is_handled)

    def test_delete_inquiry(self):
        resp = self.client.post(
            reverse("superadmin:inquiry_delete", args=[self.contact.id])
        )
        self.assertRedirects(resp, reverse("superadmin:inquiries"))
        self.assertFalse(ContactInquiry.objects.filter(pk=self.contact.id).exists())


class SuperAdminContentTests(TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        import trading.content as content_module

        self.admin = User.objects.create_superuser(
            "writer", "writer@example.com", "pass12345"
        )
        self.client.force_login(self.admin)
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.patcher = patch.object(
            content_module, "CONTENT_ROOT", Path(self.tmpdir.name)
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_create_edit_and_delete_article(self):
        resp = self.client.post(
            reverse("superadmin:content_create", args=["articles"]),
            {
                "slug": "hello-world",
                "title": "Hello World",
                "description": "A first article",
                "excerpt": "Excerpt here",
                "date": "2026-12-28",
                "category": "Backtest Teardown",
                "read_time": "5 min read",
                "author": "QuantBots Research",
                "body": "## Heading\n\nSome **markdown**.",
                "extra": "faq_q1: Why?\nfaq_a1: Because.",
            },
        )
        self.assertRedirects(
            resp, reverse("superadmin:content_list", args=["articles"])
        )
        path = Path(self.tmpdir.name) / "articles" / "hello-world.md"
        self.assertTrue(path.exists())
        text = path.read_text()
        self.assertIn("title: Hello World", text)
        self.assertIn("faq_q1: Why?", text)

        resp = self.client.post(
            reverse("superadmin:content_edit", args=["articles", "hello-world"]),
            {
                "title": "Hello World Updated",
                "description": "Changed",
                "excerpt": "",
                "date": "2026-12-29",
                "category": "Backtest Teardown",
                "read_time": "6 min read",
                "author": "",
                "body": "Updated body.",
                "extra": "faq_q1: Why?\nfaq_a1: Because.",
            },
        )
        self.assertRedirects(
            resp, reverse("superadmin:content_list", args=["articles"])
        )
        text = path.read_text()
        self.assertIn("title: Hello World Updated", text)
        self.assertIn("Updated body.", text)

        resp = self.client.post(
            reverse("superadmin:content_delete", args=["articles", "hello-world"])
        )
        self.assertRedirects(
            resp, reverse("superadmin:content_list", args=["articles"])
        )
        self.assertFalse(path.exists())

    def test_create_rejects_duplicate_slug(self):
        url = reverse("superadmin:content_create", args=["learn"])
        payload = {
            "slug": "dup",
            "title": "Dup",
            "body": "Body",
            "date": "2026-12-28",
        }
        self.client.post(url, payload)
        resp = self.client.post(url, payload)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "already exists")

    def test_unknown_collection_is_404(self):
        resp = self.client.get(reverse("superadmin:content_list", args=["bogus"]))
        self.assertEqual(resp.status_code, 404)

    def test_invalid_slug_is_404_not_500(self):
        resp = self.client.get(
            reverse("superadmin:content_edit", args=["articles", "bad_slug"])
        )
        self.assertEqual(resp.status_code, 404)

    def test_content_pages_render(self):
        resp = self.client.post(
            reverse("superadmin:content_create", args=["legal"]),
            {
                "slug": "privacy-copy",
                "title": "Privacy Copy",
                "description": "Test",
                "date": "2026-12-28",
                "body": "Body",
                "extra": "",
            },
        )
        self.assertEqual(resp.status_code, 302)
        pages = [
            reverse("superadmin:content_list", args=["legal"]),
            reverse("superadmin:content_create", args=["legal"]),
            reverse("superadmin:content_edit", args=["legal", "privacy-copy"]),
            reverse("superadmin:content_delete", args=["legal", "privacy-copy"]),
        ]
        for url in pages:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

class SuperAdminTradeListTests(TestCase):
    def setUp(self):
        from django.utils import timezone
        self.admin = User.objects.create_superuser(
            "traderoot", "traderoot@example.com", "pass12345"
        )
        self.client.force_login(self.admin)
        self.account = TradingAccount.objects.create(name="Trade Desk")
        self.bot = BotConfig.objects.create(
            name="stddev bot",
            account=self.account,
            symbol="TQQQUSDT",
            interval="15m",
            strategy_type="stddev",
            initial_capital=Decimal("10000"),
            current_cash=Decimal("10000"),
        )
        now = timezone.now()
        Trade.objects.create(
            bot_config=self.bot,
            symbol="TQQQUSDT",
            status="CLOSED",
            side="LONG",
            entry_time=now,
            entry_price=Decimal("100"),
            quantity=Decimal("1"),
            cost=Decimal("100"),
            exit_time=now,
            exit_price=Decimal("102"),
            net_revenue=Decimal("102"),
            pnl=Decimal("2"),
            pnl_pct=Decimal("2.0"),
            is_win=True,
            entry_email_sent_at=now,
            close_email_sent_at=now,
        )

    def test_trade_list_shows_email_status(self):
        resp = self.client.get(reverse("superadmin:trades"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "TQQQUSDT")
        self.assertContains(resp, "Trade Opened email sent")
        self.assertContains(resp, "Trade Closed email sent")

