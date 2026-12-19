"""Take out the two contracts the owner asked to be rid of on 19 December 2026 because Upya has never had them.

They were never activated and nobody paid on them. Nothing is deleted: HQ can put them back from the Upya page.
Any of the checks failing leaves a contract exactly as it was.
"""
from django.db import migrations
from django.utils import timezone

NUMBERS = ["TS-MW-54244512", "TS-MW-16641583"]


def take_out(apps, schema_editor):
    Contract = apps.get_model("portal", "PaymentContract")
    Upya = apps.get_model("upya_sync", "UpyaContract")
    Application = apps.get_model("applications", "FinancingApplication")
    Payout = apps.get_model("commissions", "MerchantContractPayout")
    AuditLog = apps.get_model("core", "AuditLog")
    if not Upya.objects.exists():
        return
    for c in Contract.objects.filter(contract_number__in=NUMBERS, status="pending_activation", amount_paid=0, deposit_paid=0,
                                     archived_at__isnull=True):
        keys = [k for k in (c.provider_contract_reference, c.payg_number, c.imei_number, c.contract_number) if k]
        in_upya = any(Upya.objects.filter(**{f"{field}__in": keys}).exists() for field in ("contract_number", "payg_number", "serial_number"))
        if in_upya or c.transactions.exists() or Payout.objects.filter(contract=c, status__in=["processing", "paid"]).exists():
            continue
        before = {}
        application = Application.objects.filter(pk=c.source_application_id).first()
        if application:
            before["application"] = application.status
            Application.objects.filter(pk=application.pk).update(status="cancelled")
        payout = Payout.objects.filter(contract=c, status__in=["pending", "approved"]).first()
        if payout:
            before["payout"] = payout.status
            Payout.objects.filter(pk=payout.pk).update(status="held", hold_reason="Contract is not in Upya")
        Contract.objects.filter(pk=c.pk).update(archived_at=timezone.now(), archived_before=before)
        AuditLog.objects.create(user=None, action="contract_not_in_upya_removed", object_type="PaymentContract", object_id=str(c.pk),
                                detail={"contract": c.contract_number, "before": before, "by": "owner's request, release 1.21.0"})


class Migration(migrations.Migration):
    dependencies = [
        ("portal", "0018_taken_out_contracts"),
        ("upya_sync", "0006_upyaofferdeal"),
        ("applications", "0027_upya_linking"),
        ("commissions", "0004_commission_plans_and_ledger"),
        ("core", "0002_queuerule_auditlog"),
    ]
    operations = [migrations.RunPython(take_out, migrations.RunPython.noop)]
