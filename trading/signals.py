"""Signal handlers that replicate strategy trades into attached account ledgers."""

from django.db.models.signals import post_save
from django.dispatch import receiver

from trading.models import AccountStrategy, Trade
from trading.services.strategy_sync import sync_strategy_to_account, sync_trade_to_accounts


@receiver(post_save, sender=Trade)
def replicate_trade_to_accounts(sender, instance, raw=False, **kwargs):
    if raw:
        return
    sync_trade_to_accounts(instance)


@receiver(post_save, sender=AccountStrategy)
def backfill_account_strategy(sender, instance, raw=False, **kwargs):
    if raw or not instance.is_active:
        return
    sync_strategy_to_account(instance)
