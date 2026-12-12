from django.urls import path

from . import hq_views

urlpatterns = [
    path("", hq_views.hq_communications, name="hq_communications"),
    path("sms/<int:sms_id>/retry/", hq_views.hq_sms_retry, name="hq_sms_retry"),
]
