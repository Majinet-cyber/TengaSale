"""Add the standard enterprise roles that do not exist yet. Existing roles are never changed."""
from django.db import migrations


def seed(apps, schema_editor):
    from accounts.roles import seed_catalogue

    seed_catalogue(StaffRole=apps.get_model("accounts", "StaffRole"), Department=apps.get_model("accounts", "Department"))


class Migration(migrations.Migration):
    dependencies = [("accounts", "0013_enterprise_roles")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
