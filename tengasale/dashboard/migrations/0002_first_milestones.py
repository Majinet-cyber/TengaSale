"""Targets HQ can switch off or add to. They are targets, not results."""
from django.db import migrations

TARGETS = {
    "signed": [1, 10, 25, 50, 100, 250, 500, 1000, 5000, 10000],
    "collected": [1, 10 ** 6, 5 * 10 ** 6, 10 ** 7, 25 * 10 ** 6, 5 * 10 ** 7, 10 ** 8, 5 * 10 ** 8, 10 ** 9],
    "paid_off": [1, 10, 50, 100, 500, 1000],
    "outstanding": [25 * 10 ** 6, 5 * 10 ** 7, 10 ** 8, 5 * 10 ** 8, 10 ** 9],
    "on_time": [90, 95],
}


def add(apps, schema_editor):
    Milestone = apps.get_model("dashboard", "Milestone")
    for metric, values in TARGETS.items():
        for value in values:
            Milestone.objects.get_or_create(metric=metric, threshold=value, defaults={"min_sample": 30 if metric == "on_time" else 0})


class Migration(migrations.Migration):
    dependencies = [("dashboard", "0001_milestones_and_visits")]
    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
