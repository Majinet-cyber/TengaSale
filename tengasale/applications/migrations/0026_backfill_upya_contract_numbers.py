"""Fill upya_contract_number for existing cases from the synced Upya asset data.

Match only by the bound IMEI (Upya asset serialNumber = IMEI 1) and only when
the Upya contract number has the real format (A + 8 digits). Ambiguous or
unmatched cases are left blank. Safe to re-run; never overwrites a value.
"""

import re

from django.db import migrations

UPYA_CONTRACT = re.compile(r"^A\d{8}$")


def backfill(apps, schema_editor):
    App = apps.get_model("applications", "FinancingApplication")
    Asset = apps.get_model("upya_sync", "UpyaAsset")
    for app in App.objects.filter(upya_contract_number="").exclude(imei_number="").only("id", "imei_number").iterator():
        numbers = set(
            n for n in Asset.objects.filter(serial_number=app.imei_number).values_list("contract_number", flat=True)
            if UPYA_CONTRACT.match(n or "")
        )
        if len(numbers) == 1:
            App.objects.filter(pk=app.pk, upya_contract_number="").update(upya_contract_number=numbers.pop())


class Migration(migrations.Migration):
    dependencies = [
        ("applications", "0025_upya_numbers"),
        ("upya_sync", "0002_outbox"),
    ]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
