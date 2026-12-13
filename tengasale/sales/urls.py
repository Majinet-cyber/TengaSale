from django.urls import path

from earnings import views as earnings_views
from . import views

urlpatterns = [
    path("", views.sales_home, name="sales_home"),
    path("api/queue-status/", views.sales_queue_status, name="sales_queue_status"),
    path("claim/", views.sales_claim_next, name="sales_claim_next"),
    path("queue/availability/", views.sales_set_availability, name="sales_set_availability"),
    path("queue/heartbeat/", views.sales_heartbeat, name="sales_heartbeat"),
    path("queue/offers/<int:offer_id>/start/", views.sales_start_offer, name="sales_start_offer"),
    path("applications/", views.sales_applications, name="sales_applications"),
    path("queue-rules/", views.sales_queue_rules, name="sales_queue_rules"),
    path("wallet/", views.sales_wallet, name="sales_wallet"),
    path("wallet/qc-penalties/<int:penalty_id>/dispute/", views.sales_qc_penalty_dispute, name="sales_qc_penalty_dispute"),
    path("spin/", earnings_views.sales_spin, name="sales_spin"),
    path("payments/", views.sales_payments, name="sales_payments"),

    # Review steps
    path("applications/<int:app_id>/detail/", views.sales_application_detail, name="sales_application_detail"),
    path("applications/<int:app_id>/", views.sales_review_summary, name="sales_review_summary"),
    path("applications/<int:app_id>/identity/", views.sales_identity_check, name="sales_identity_check"),
    path("applications/<int:app_id>/address/", views.sales_address_check, name="sales_address_check"),
    path("applications/<int:app_id>/customer-call/", views.sales_customer_call, name="sales_customer_call"),
    path("applications/<int:app_id>/call-recordings/upload/", views.sales_upload_call_recording, name="sales_upload_call_recording"),
    path("call-recordings/<int:recording_id>/", views.sales_call_recording_file, name="sales_call_recording_file"),
    path("call-recordings/<int:recording_id>/delete/", views.sales_delete_call_recording, name="sales_delete_call_recording"),
    path("applications/<int:app_id>/call-questionnaire/", views.sales_call_questionnaire, name="sales_call_questionnaire"),
    path("applications/<int:app_id>/guarantor-call/", views.sales_guarantor_call, name="sales_guarantor_call"),
    path("applications/<int:app_id>/income/", views.sales_income_check, name="sales_income_check"),
    path("applications/<int:app_id>/review/", views.sales_final_review, name="sales_final_review"),
    path("applications/<int:app_id>/confirm-approve/", views.sales_confirm_approve, name="sales_confirm_approve"),

    # Field marking (Part B)
    path("applications/<int:app_id>/mark-field/", views.sales_mark_field, name="sales_mark_field"),
    path("applications/<int:app_id>/field-reviews/", views.sales_field_reviews, name="sales_field_reviews"),
    path("field-reviews/<int:review_id>/dismiss/", views.sales_dismiss_field_review, name="sales_dismiss_field_review"),
    path("field-reviews/<int:review_id>/accept/", views.sales_accept_field_review, name="sales_accept_field_review"),

    # Correction link
    path("applications/<int:app_id>/correction-link/", views.sales_send_correction_link, name="sales_correction_link"),

    # IMEI verification
    path("applications/<int:app_id>/imei-recheck/", views.sales_imei_recheck, name="sales_imei_recheck"),
    path("applications/<int:app_id>/imei-override/", views.sales_imei_override, name="sales_imei_override"),

    # Emergency payout requests
    path("emergency-payout/", views.sales_emergency_payout_request, name="sales_emergency_payout_request"),
    path("emergency-payout/<int:payout_id>/cancel/", views.sales_emergency_payout_cancel, name="sales_emergency_payout_cancel"),
]
