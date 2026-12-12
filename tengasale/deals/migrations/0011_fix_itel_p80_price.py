"""Owner-confirmed price fix (2026-12-12): itel P80 sells at MWK 770,000.

The offer stored two different cash prices (cash_price 770,000 and a mistyped
default_cash_price 77,000), which blocked publication. Only that exact
conflict is corrected; any other value is left for HQ to resolve.
"""
from decimal import Decimal

from django.db import migrations
from django.db.models import F

REAL = Decimal("770000")
TYPO = Decimal("77000")


def fix_price(apps, schema_editor):
    DeviceDeal = apps.get_model("deals", "DeviceDeal")
    DeviceDeal.objects.filter(
        brand__name__iexact="itel",
        model_name__iregex=r"^\s*(itel\s+)?p80\s*$",
        cash_price=REAL,
        default_cash_price=TYPO,
    ).update(default_cash_price=REAL, pricing_version=F("pricing_version") + 1)


class Migration(migrations.Migration):
    dependencies = [("deals", "0010_offer_pending_draft")]
    operations = [migrations.RunPython(fix_price, migrations.RunPython.noop)]
