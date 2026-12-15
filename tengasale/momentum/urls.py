from django.urls import path

from . import views

urlpatterns = [
    path("", views.momentum, name="momentum"),
    path("hq/rules/", views.hq_momentum_rules, name="hq_momentum_rules"),
]
