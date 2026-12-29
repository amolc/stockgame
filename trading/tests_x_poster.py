"""Tests for the X/Twitter card poster."""

import os
from unittest.mock import patch

from django.test import SimpleTestCase

from trading.services.x_poster import X_ENV, is_configured, post_strategy_cards


class XPosterTests(SimpleTestCase):
    def test_not_configured_skips_without_calling_x(self):
        with patch.dict(os.environ, {name: "" for name in X_ENV}, clear=False):
            self.assertFalse(is_configured())
            result = post_strategy_cards()
        self.assertFalse(result["posted"])
        self.assertIn("not configured", result["reason"])
