"""
Restore the signed daily/monthly instalment on contracts whose stored
instalment drifted below the agreement.

Until December 2026, every repayment recalculated the daily price as
remaining / (full term x 30), so the stored instalment shrank after each
payment. The signed agreement (contracts.Contract) never changed, so it is the
authoritative source. This command never invents a price: a contract with no
signed instalment on record is reported and left alone.

Dry run by default. Nothing is written unless --apply is passed, and every
change is written to the AuditLog with the before and after values.

    python manage.py restore_contracted_instalments            # report only
    python manage.py restore_contracted_instalments --apply    # write changes
"""
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import AuditLog
from portal.models import PaymentContract

OPEN_STATUSES = (
    PaymentContract.STATUS_ACTIVE,
    PaymentContract.STATUS_OVERDUE,
    PaymentContract.STATUS_LOCKED,
    PaymentContract.STATUS_PENDING_ACTIVATION,
)


def signed_instalments(contract):
    """Return (daily, monthly) from the signed agreement, or (None, None)."""
    application = contract.source_application
    legal = getattr(application, "contract", None) if application else None
    daily = Decimal(str(getattr(legal, "daily_payment", 0) or 0)) if legal else Decimal("0")
    monthly = Decimal(str(getattr(legal, "monthly_payment", 0) or 0)) if legal else Decimal("0")
    if daily <= 0:
        return None, None
    return daily, monthly if monthly > 0 else None


class Command(BaseCommand):
    help = "Restore drifted instalments to the signed agreement (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Write the corrections.")

    def handle(self, *args, apply=False, **options):
        drifted = unknown = unchanged = 0
        qs = PaymentContract.objects.filter(status__in=OPEN_STATUSES).select_related("source_application")
        for contract in qs.iterator():
            daily, monthly = signed_instalments(contract)
            if daily is None:
                unknown += 1
                self.stdout.write(f"  no signed instalment on record: {contract.contract_number}")
                continue
            if contract.daily_price >= daily:
                unchanged += 1
                continue
            drifted += 1
            self.stdout.write(
                f"  {contract.contract_number}: daily {contract.daily_price} -> {daily}"
                + (f", monthly {contract.thirty_day_price} -> {monthly}" if monthly else "")
            )
            if not apply:
                continue
            with transaction.atomic():
                locked = PaymentContract.objects.select_for_update().get(pk=contract.pk)
                before = {"daily_price": str(locked.daily_price), "thirty_day_price": str(locked.thirty_day_price)}
                locked.daily_price = daily
                fields = ["daily_price", "updated_at"]
                if monthly:
                    locked.thirty_day_price = monthly
                    fields.append("thirty_day_price")
                locked.save(update_fields=fields)
                AuditLog.objects.create(
                    user=None,
                    action=AuditLog.ACTION_PAYMENT,
                    object_type="PaymentContract",
                    object_id=str(locked.pk),
                    detail={
                        "event": "contracted_instalment_restored",
                        "before": before,
                        "after": {"daily_price": str(daily), "thirty_day_price": str(monthly or locked.thirty_day_price)},
                        "source": "contracts.Contract (signed agreement)",
                    },
                )
        mode = "Applied" if apply else "Dry run"
        self.stdout.write(self.style.SUCCESS(
            f"{mode}: {drifted} drifted, {unchanged} already correct, {unknown} without a signed instalment."
        ))
