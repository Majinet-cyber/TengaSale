from django.urls import path

from . import views

urlpatterns = [
    path("integrations/upya/webhook/", views.upya_webhook, name="upya_webhook"),
    path("hq/integrations/upya/", views.integration_health, name="upya_health"),
    path("hq/integrations/upya/refresh/", views.manual_refresh, name="upya_refresh"),
    path("hq/portfolio/upya/", views.portfolio, name="upya_portfolio"),
]
