from django.apps import AppConfig


class WebsiteConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "website"
    verbose_name = "Public Website"

    def ready(self):
        from django.db.models.signals import post_delete, post_save

        from deals.models import DeviceBrand, DeviceDeal

        def _drop_snapshot(**_kwargs):
            # A price or publication change must never be hidden behind the
            # last-good catalogue snapshot.
            from .views import invalidate_public_catalogue_snapshot

            invalidate_public_catalogue_snapshot()

        for model in (DeviceDeal, DeviceBrand):
            post_save.connect(_drop_snapshot, sender=model, weak=False, dispatch_uid=f"website-snapshot-save-{model.__name__}")
            post_delete.connect(_drop_snapshot, sender=model, weak=False, dispatch_uid=f"website-snapshot-del-{model.__name__}")
