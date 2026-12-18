from django.views.generic import RedirectView
from django.conf import settings
from django.contrib import admin
from django.urls import path, include, re_path
from django.views.generic import TemplateView
from earnings.views import payments_home
from website import views as website_views
from config.health import healthz, readyz
from config.media_views import serve_media
from applications.didit_views import didit_callback_done, didit_webhook
from payments import api_views as payment_api_views

from core import release_views

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("readyz/", readyz, name="readyz"),
    path("", website_views.landing, name="public_home"),
    # Django admin signs in through Tenga's login so two-step sign-in applies.
    path("admin/login/", RedirectView.as_view(url="/accounts/login/?next=/admin/", permanent=False)),
    path("admin/", admin.site.urls),

    # New clean app routing
    path("sales/", include("sales.urls")),
    path("pay/", include("portal.urls")),

    path("", include("upya_sync.urls")),
    path("", include("dashboard.urls")),
    path("accounts/", include("accounts.urls")),
    path("applications/", include("applications.urls")),
    path("kyc/didit/done/", didit_callback_done, name="didit_callback_done"),
    path("api/ussd/", payment_api_views.ussd_callback, name="ussd_callback"),
    path("api/ussd/events/", payment_api_views.ussd_events_callback, name="ussd_events_callback"),
    path("api/sms/delivery-reports/", payment_api_views.sms_delivery_report_callback, name="sms_delivery_report_callback"),
    path("api/webhooks/didit/", didit_webhook, name="didit_webhook"),
    path("api/payments/", include("payments.api_urls")),
    path("momentum/", include("momentum.urls")),
    path("deals/", include("deals.urls")),
    path("tengasale/hq/products/", include("deals.hq_urls")),
    path("tengasale/hq/communications/", include("communications.hq_urls")),
    path("earnings/", include("earnings.urls")),
    path("payments/", payments_home, name="payments_home"),
    path("hq/payments/", include("payments.urls", namespace="payments")),
    path("tengasale/underwriter/", include("approvals.urls")),
    path("approvals/", include("approvals.legacy_urls")),
    path("contracts/", include("contracts.urls")),
    path("", include("financing.urls")),
    path("api/tengasale/", include("financing.api_urls")),

    # Merchant Administrator portal
    path("merchant/", include("merchants.urls")),
    path("tengasale/merchant-admin/", include("merchant_admin.urls")),

    # Device Lock Integration Layer
    path("", include("device_lock.urls")),

    # Notifications
    path("notifications/", include("notifications.urls")),

    # Private recommerce operations (authenticated and role checked).
    path("tengasale/recommerce/", include("recommerce.urls")),
    path("protect/", include("protect.urls")),

    # Tech Support portal
    path("tengasale/support/", include("support.urls")),

    # Public website secondary URLs.
    path("site/", include("website.urls")),

    # Release metadata (version, build, notes) and About Tenga
    path("api/app-version/", release_views.app_version, name="app_version"),
    path("about/", release_views.about, name="about_tenga"),
    path("about/notes-seen/", release_views.release_notes_seen, name="release_notes_seen"),
    # PWA offline fallback
    path("offline/", TemplateView.as_view(template_name="offline.html"), name="offline"),
]

# Private media (KYC, signatures, CVs, contract PDFs) is always served through the
# permission-checked view, in development too, from the configured storage.
urlpatterns += [
    re_path(r"^media/(?P<path>.+)$", serve_media, name="serve_media"),
]
