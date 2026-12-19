"""Upya is the official list of contracts. One that Upya has never heard of, and that nobody has paid on, is taken out of Tenga.

Nothing is deleted: the record stays in the database, hidden everywhere, and can be put back.
"""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import PaymentContract

REASON = "Contract is not in Upya"


class CannotRetire(Exception):
    pass


def why_not(contract) -> str:
    """Why this contract must stay, or an empty string."""
    from commissions.models import MerchantContractPayout
    from upya_sync.models import UpyaContract

    if not UpyaContract.objects.exists():
        return "Nothing has been copied from Upya yet, so this cannot be checked."
    keys = [k for k in (contract.provider_contract_reference, contract.payg_number, contract.imei_number, contract.contract_number) if k]
    if UpyaContract.objects.filter(Q(contract_number__in=keys) | Q(payg_number__in=keys) | Q(serial_number__in=keys)).exists():
        return "This contract is in Upya."
    if contract.amount_paid or contract.deposit_paid or contract.transactions.exists():
        return "Money is recorded on this contract. Match it in Upya first."
    if contract.status not in (PaymentContract.STATUS_PENDING_ACTIVATION, PaymentContract.STATUS_CANCELLED):
        return "This contract has been active. Match it in Upya first."
    if MerchantContractPayout.objects.filter(contract=contract, status__in=("processing", "paid")).exists():
        return "The shop has been paid for this phone. Match it in Upya first."
    return ""


def retire(contract, user):
    """Hide the contract, close its application and hold the shop's payout, remembering how each stood."""
    from applications.models import FinancingApplication
    from commissions.models import MerchantContractPayout
    from core.models import AuditLog

    with transaction.atomic():
        contract = PaymentContract.everything.select_for_update().get(pk=contract.pk)
        if contract.archived_at:
            return
        reason = why_not(contract)
        if reason:
            raise CannotRetire(reason)
        before = {}
        application = FinancingApplication.objects.filter(pk=contract.source_application_id).first()
        if application:
            before["application"] = application.status
            FinancingApplication.objects.filter(pk=application.pk).update(status="cancelled")
        payout = MerchantContractPayout.objects.filter(contract=contract, status__in=("pending", "approved")).first()
        if payout:
            before["payout"] = payout.status
            MerchantContractPayout.objects.filter(pk=payout.pk).update(status="held", hold_reason=REASON)
        PaymentContract.everything.filter(pk=contract.pk).update(archived_at=timezone.now(), archived_before=before)
        AuditLog.objects.create(user=user, action="contract_not_in_upya_removed", object_type="PaymentContract",
                                object_id=str(contract.pk), detail={"contract": contract.contract_number, "before": before})


def put_back(contract, user):
    from applications.models import FinancingApplication
    from commissions.models import MerchantContractPayout
    from core.models import AuditLog

    with transaction.atomic():
        contract = PaymentContract.everything.select_for_update().get(pk=contract.pk)
        if not contract.archived_at:
            return
        before = contract.archived_before
        if before.get("application"):
            FinancingApplication.objects.filter(pk=contract.source_application_id, status="cancelled").update(status=before["application"])
        if before.get("payout"):
            MerchantContractPayout.objects.filter(contract=contract, status="held", hold_reason=REASON).update(
                status=before["payout"], hold_reason="")
        PaymentContract.everything.filter(pk=contract.pk).update(archived_at=None, archived_before={})
        AuditLog.objects.create(user=user, action="contract_put_back", object_type="PaymentContract",
                                object_id=str(contract.pk), detail={"contract": contract.contract_number})
