from django.urls import path

from . import views

urlpatterns = [
    path("integrations/upya/webhook/", views.upya_webhook, name="upya_webhook"),
    path("hq/integrations/upya/", views.integration_health, name="upya_health"),
    path("hq/integrations/upya/test/", views.test_connection, name="upya_test"),
    path("hq/integrations/upya/not-in-upya/", views.not_in_upya, name="upya_not_in_upya"),
    path("hq/integrations/upya/refresh/", views.manual_refresh, name="upya_refresh"),
    path("hq/portfolio/upya/", views.portfolio, name="upya_portfolio"),
    path("hq/portfolio/upya/review/", views.review_contracts, name="upya_review"),
    path("hq/portfolio/upya/contract/<str:number>/", views.contract_detail, name="upya_contract"),
    path("hq/integrations/paytrigger/", views.paytrigger_setup, name="hq_paytrigger"),
    path("hq/integrations/upya/transfers/", views.outbox_worklist, name="upya_outbox"),
    path("hq/integrations/upya/phones/", views.phone_links, name="upya_phone_links"),
]
