from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver


@receiver(post_save, sender="applications.FinancingApplication", dispatch_uid="credit_automation_submission")
def route_submission(sender, instance, raw=False, **kwargs):
    if raw or instance.status != "pending_review" or instance.submitted_at is None:
        return
    from .automation import submission_saved

    transaction.on_commit(lambda: submission_saved(instance))
