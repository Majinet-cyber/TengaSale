from django.apps import AppConfig


class UpyaSyncConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "upya_sync"
    verbose_name = "Upya portfolio mirror"
