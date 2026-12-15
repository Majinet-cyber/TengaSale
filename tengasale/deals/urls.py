from django.urls import path
from . import views

urlpatterns = [
    path("", views.all_deals, name="all_deals"),
    path("<int:deal_id>/plans/", views.deal_plans, name="deal_plans"),
]
