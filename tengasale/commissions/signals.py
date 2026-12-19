"""Feed real events to the commission engine. Runs after the database commit
and never lets a commission problem break a payment or contract update."""
import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)

COUNTING_STATUSES = {"active", "overdue", "locked", "completed"}


def _safely(fn, *args):
    try:
        fn(*args)
    except Exception:  # never block money or contract flows
        logger.exception("Commission engine failed for %s", args[:1])


@receiver(post_save, sender="portal.PaymentContract")
def contract_saved(sender, instance, **kwargs):
    if instance.status not in COUNTING_STATUSES:
        return
    from .engine import record_event
    from .plan_models import CommissionRule

    transaction.on_commit(lambda: _safely(record_event, instance, CommissionRule.EVENT_ACTIVATION))


@receiver(post_save, sender="portal.PaymentTransaction")
def payment_saved(sender, instance, **kwargs):
    if not instance.payment_contract_id:
        return
    if instance.status == "reversed":
        from .engine import hold_if_not_activated

        transaction.on_commit(lambda: _safely(hold_if_not_activated, instance.payment_contract))
        return
    if instance.status != "paid":
        return
    from .engine import record_event, refresh_statuses
    from .plan_models import CommissionEntry, CommissionRule

    def run():
        contract = instance.payment_contract
        contract.refresh_from_db()
        record_event(contract, CommissionRule.EVENT_ACTIVATION)
        record_event(contract, CommissionRule.EVENT_COLLECTION_MILESTONE)
        refresh_statuses(CommissionEntry.objects.filter(contract=contract))

    transaction.on_commit(lambda: _safely(run))
