from django.urls import path

from . import hq_views

urlpatterns = [
    path("", hq_views.hq_products, name="hq_products"),
    path("new/", hq_views.hq_product_new, name="hq_product_new"),
    path("<int:deal_id>/", hq_views.hq_product_edit, name="hq_product_edit"),
    path("<int:deal_id>/quote/", hq_views.hq_product_quote_fragment, name="hq_product_quote"),
]
