"""Load the same reference data used by the address form."""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from geography.data import DIRECTORY, MALAWI_TAS_BY_REGION
from geography.models import District, Region, TraditionalAuthority

MALAWI_DATA = MALAWI_TAS_BY_REGION


def _canonical_row(manager, name, old_name, **parents):
    """Reuse a legacy row in place, preserving its primary key and all references."""
    existing = manager.filter(name=name, **parents).first()
    if existing:
        return existing
    if old_name:
        legacy = manager.filter(name=old_name, **parents).first()
        if legacy:
            legacy.name = name
            legacy.save(update_fields=["name"])
            return legacy
    return manager.get_or_create(name=name, **parents)[0]


class Command(BaseCommand):
    help = "Add missing Malawi regions, districts, cities and TA/STA names without changing applications."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Print coverage without writing.")
        parser.add_argument("--clear", action="store_true", help="Delete all geography rows before seeding.")

    @transaction.atomic
    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        if options["clear"] and not dry_run:
            from core.demo_guard import refuse_on_live_server

            refuse_on_live_server("--clear deletes every place name")
            # The pre-existing opt-in reset is never part of deployment.
            Region.objects.all().delete()
        aliases = {"Mzuzu City": "Mzuzu", "Nkhata Bay": "Nkhatabay"}
        places = 0
        for region_name, districts in MALAWI_DATA.items():
            if not dry_run:
                region = _canonical_row(Region.objects, region_name, region_name + " Region")
            for name, names in districts.items():
                if not names and not name.endswith(" City"):
                    raise CommandError(f"Missing authority list for {name}")
                if len(names) != len(set(names)):
                    raise CommandError(f"Duplicate authorities for {name}")
                places += len(names)
                if dry_run:
                    self.stdout.write(f"{region_name} / {name} — {len(names)} authorities")
                    continue
                district = _canonical_row(District.objects, name, aliases.get(name), region=region)
                present = set(district.traditional_authorities.values_list("name", flat=True))
                missing = set(names) - present
                if missing:
                    TraditionalAuthority.objects.bulk_create(
                        [TraditionalAuthority(district=district, name=n) for n in sorted(missing)],
                        ignore_conflicts=True,
                    )
                    if missing.difference(district.traditional_authorities.values_list("name", flat=True)):
                        raise CommandError(f"Could not seed {name}")
        label = "Dry run complete. Would seed" if dry_run else "Malawi directory verified"
        self.stdout.write(self.style.SUCCESS(
            f"{label}: {len(DIRECTORY)} regions, "
            f"{sum(map(len, DIRECTORY.values()))} districts/cities, {places} authorities."
        ))
