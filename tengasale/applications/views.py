import logging
import time
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import merchant_required
from core.business_hours import business_hours_context
from deals.models import DeviceDeal
from geography.data import address_directory

from deals.brand_utils import BRAND_STATIC_LOGOS, brand_logo_url, canonical_brand, get_brand_logo, ordered_brand_names

from .lifecycle import journey
from .forms import (
    CustomerDetailsForm,
    KYCForm,
    LocationNextOfKinForm,
    SignatureCaptureForm,
    SignatureForm,
    WorkProofForm,
)
from .flow_helpers import (
    MERCHANT_DRAFT_STATUSES,
    saved_drafts,
    KYC_IMAGE_FIELDS,
    application_has_complete_deal,
    kyc_completion_flags,
    kyc_evidence_problems,
    kyc_images_complete,
    kyc_missing_image_labels,
    location_step_complete,
    customer_details_complete,
    merchant_application_continue_url,
    merchant_next_step_after_deal_selection,
    redirect_if_deal_required,
    redirect_if_kyc_required,
    stored_file_exists,
    work_step_complete,
)
from .kyc_utils import KYCImageError, process_kyc_upload
from .models import ApplicationCorrectionToken, ApplicationFieldReview, FinancingApplication

logger = logging.getLogger("tengasale.applications")

ACTIVE_STATUSES = [
    "customer_details",
    "device_selection",
    "kyc",
    "kyc_capture",
    "location_details",
    "work_details",
    "signature",
    "correction_requested",
    "sent_back",
    "submitted",
    "pending_review",
    "resubmitted",
    "under_review",
    "approved",
    "approved_pending_device_lock",
    "device_locked",
    "contract_terms",
    "contract_signature",
    "imei_entry",
    "contract_creating",
    "warranty_check",
    "locking",
    "deposit_pending",
    "imei_required",
]

BLOCKING_CONTRACT_STATUSES = [
    "approved",
    "approved_pending_device_lock",
    "device_locked",
    "active_contract",
    "contract_terms",
    "contract_signature",
    "imei_entry",
    "contract_creating",
    "warranty_check",
    "locking",
    "deposit_pending",
    "contract_complete",
]

PENDING_DEPOSIT_STATUSES = {"deposit_pending"}
AUTO_ARCHIVE_REASON = "Auto-archived: deposit not paid within 48 hours"


def archive_unpaid_deposit_applications(cutoff=None):
    cutoff = cutoff or (timezone.now() - timedelta(hours=48))
    qs = FinancingApplication.objects.filter(
        status__in=PENDING_DEPOSIT_STATUSES,
        created_at__lt=cutoff,
    ).select_related("contract", "payment_contract")
    archived = 0
    for old_app in qs:
        if getattr(getattr(old_app, "contract", None), "deposit_paid", False):
            continue
        payment_contract = getattr(old_app, "payment_contract", None)
        if payment_contract and getattr(payment_contract, "deposit_paid", 0):
            continue
        old_status = old_app.status
        old_app.status = "cancelled"
        old_app.review_status = ""
        old_app.save(update_fields=["status", "review_status"])
        if payment_contract and payment_contract.status != "completed":
            payment_contract.status = "cancelled"
            payment_contract.save(update_fields=["status"])
        try:
            from core.models import AuditLog

            AuditLog.objects.create(
                user=None,
                action="auto_archive_unpaid_deposit",
                object_type="FinancingApplication",
                object_id=str(old_app.pk),
                detail={
                    "application_number": old_app.application_number,
                    "old_status": old_status,
                    "new_status": old_app.status,
                    "reason": AUTO_ARCHIVE_REASON,
                },
                reason=AUTO_ARCHIVE_REASON,
            )
        except Exception:
            logger.exception("Failed to audit unpaid deposit archive for application %s", old_app.pk)
        archived += 1
    return archived


def _strong_identifier_duplicate(app, national_id="", customer_phone=""):
    archive_unpaid_deposit_applications()
    q = Q()
    if national_id:
        q |= Q(national_id__iexact=national_id)
    if customer_phone:
        digits = "".join(c for c in customer_phone if c.isdigit())[-9:]
        if digits:
            q |= Q(customer_phone__endswith=digits)
    if not q:
        return None
    return (
        FinancingApplication.objects.filter(q, status__in=BLOCKING_CONTRACT_STATUSES)
        .exclude(pk=app.pk)
        .select_related("contract", "payment_contract")
        .order_by("-created_at")
        .first()
    )


def merchant_application(request, app_id):
    return get_object_or_404(FinancingApplication, id=app_id, created_by=request.user)


def user_can_view_application(user, app):
    return app.created_by_id == user.id


def geography_json_data():
    return address_directory()


@merchant_required
def new_application(request):
    # Block unsigned merchants from creating new applications
    from merchants.models import Merchant
    merchant = Merchant.objects.filter(owner=request.user).first()
    if merchant and not merchant.has_signed_agreement:
        return render(request, "merchants/agreement_required.html", {"merchant": merchant})

    app = _get_or_create_blank_draft(request.user)
    # A phone picked on Deals is only a suggestion: the device step checks and prices it again.
    deal, term = request.GET.get("deal", ""), request.GET.get("term", "")
    if deal.isdigit():
        request.session["preferred_deal"] = {"app": app.id, "deal": int(deal), "term": int(term) if term.isdigit() else None}
    return redirect("edit_customer_details", app_id=app.id)


def _get_or_create_blank_draft(user):
    """One blank draft per merchant.

    Refresh, back/forward, double taps and parallel tabs all land on the same
    untouched draft instead of minting new cases. The merchant's user row is
    locked so two simultaneous requests cannot both create.
    """
    from django.contrib.auth import get_user_model
    from django.db import transaction

    with transaction.atomic():
        get_user_model().objects.select_for_update().filter(pk=user.pk).first()
        blank = (
            FinancingApplication.objects.filter(
                created_by=user,
                status__in=("started", "draft"),
                customer_name="",
                customer_phone="",
                national_id="",
                deal__isnull=True,
            )
            .order_by("-id")
            .first()
        )
        if blank:
            return blank
        return FinancingApplication.objects.create(created_by=user, status="started")


@merchant_required
def edit_customer_details(request, app_id):
    app = merchant_application(request, app_id)
    bh = business_hours_context()

    if request.method == "POST":
        form = CustomerDetailsForm(request.POST, instance=app)
        if form.is_valid():
            app = form.save(commit=False)
            app.monthly_income = app.exact_monthly_income
            app.income_source = app.occupation
            app.status = "customer_details"
            # Auto-flag third-party phone user for risk review
            phone_user = form.cleaned_data.get("phone_user", "")
            app.third_party_phone_user_risk_flagged = bool(phone_user and phone_user != "customer_self")

            # Check for active contract/application using strong identifiers.
            national_id = form.cleaned_data.get("national_id", "").strip().upper()
            customer_phone = form.cleaned_data.get("customer_phone", "").strip()
            duplicate = _strong_identifier_duplicate(app, national_id=national_id, customer_phone=customer_phone)
            if duplicate:
                own_case = duplicate.created_by_id == request.user.id
                if own_case:
                    msg = (
                        f"You already have an open case for this customer ({duplicate.application_number}). "
                        "Continue that case instead."
                    )
                else:
                    # Opaque for other merchants: no reference, status or merchant name.
                    msg = (
                        "This customer can't start a new application right now. "
                        "Contact Tenga support if you think this is wrong."
                    )
                field = "national_id" if national_id and (duplicate.national_id or "").upper() == national_id else "customer_phone"
                form.add_error(field, msg)
                messages.error(request, msg)
                return render(request, "applications/customer_details.html", {
                    "app": app,
                    "form": form,
                    "has_active_contract": True,
                    "existing_active_application": duplicate if own_case else None,
                    **bh,
                })

            previous_phone = app.__class__.objects.filter(pk=app.pk).values_list("customer_phone", flat=True).first()
            phone_changed = bool(app.customer_phone and app.customer_phone != previous_phone)
            if phone_changed:
                app.phone_verified = False
                app.phone_verification_status = "not_sent"
            app.save()
            if app.customer_phone and app.phone_verification_status in ("not_sent", "failed") and not app.phone_verified:
                try:
                    from communications.services import generate_phone_otp
                    generate_phone_otp(app.customer_phone, application=app)
                except Exception:
                    logger.exception("Failed to generate OTP for application %s", app.pk)
                    app.phone_verification_status = "failed"
                    app.save(update_fields=["phone_verification_status"])
            if request.GET.get("save_exit") == "1":
                messages.success(request, "Draft saved. Resume it from Home.")
                return redirect("merchant_dashboard")
            messages.success(request, "Customer details saved.")
            return redirect("choose_device", app_id=app.id)
    else:
        form = CustomerDetailsForm(instance=app)

    from integrations.didit import KYC_STATUS_DISPLAY

    return render(request, "applications/customer_details.html", {
        "app": app,
        "form": form,
        "kyc_status_label": KYC_STATUS_DISPLAY.get(app.kyc_status, "Not Started"),
        **bh,
    })


@merchant_required
@require_POST
def send_phone_otp(request, app_id):
    app = merchant_application(request, app_id)
    if not app.customer_phone:
        messages.warning(request, "Save the customer phone number before sending an OTP.")
        return redirect("edit_customer_details", app_id=app.id)
    try:
        from communications.services import generate_phone_otp
        generate_phone_otp(app.customer_phone, application=app)
        messages.success(request, "Phone OTP sent.")
    except Exception:
        logger.exception("Failed to send OTP for application %s", app.pk)
        app.phone_verification_status = "failed"
        app.save(update_fields=["phone_verification_status"])
        messages.warning(request, "OTP could not be sent right now. You can continue and retry later.")
    return redirect("edit_customer_details", app_id=app.id)


@merchant_required
@require_POST
def verify_phone_otp(request, app_id):
    app = merchant_application(request, app_id)
    otp_code = (request.POST.get("otp_code") or "").strip()
    if not otp_code:
        app.phone_verification_status = "skipped"
        app.phone_verified = False
        app.save(update_fields=["phone_verification_status", "phone_verified"])
        messages.info(request, "Phone OTP skipped. You can continue the application.")
        return redirect("edit_customer_details", app_id=app.id)
    try:
        from communications.services import verify_phone_otp as _verify_phone_otp
        if _verify_phone_otp(app.customer_phone, otp_code, application=app):
            messages.success(request, "Phone number verified.")
        else:
            messages.warning(request, "OTP did not match. You can continue or retry.")
    except Exception:
        logger.exception("Failed to verify OTP for application %s", app.pk)
        messages.warning(request, "OTP verification failed. You can continue the application.")
    return redirect("edit_customer_details", app_id=app.id)


def _plan_payload(deal, cash_price=None):
    """Plan buttons: each offered length with its total and genuine saving vs 12 months."""
    from deals.quote import plan_options

    return [
        {"term": q.term_months, "total": str(q.total_payable), "saving": str(q.term_saving),
         "deposit": str(q.deposit), "installment": str(q.installment)}
        for q in plan_options(deal, cash_price=cash_price) if q.is_valid
    ]


@merchant_required
def choose_device(request, app_id):
    app = merchant_application(request, app_id)
    if not customer_details_complete(app):
        messages.warning(request, "Complete customer details before choosing a deal.")
        return redirect("edit_customer_details", app_id=app.id)
    from deals.catalog import merchant_offer_queryset, offer_payload

    deals = merchant_offer_queryset()
    deal_options = [
        {
            **offer_payload(deal),
            "brand_logo_url": get_brand_logo(deal.brand.name),
            "min_cash_price": str(deal.min_cash_price if deal.has_price_range else deal.selling_price),
            "max_cash_price": str(deal.max_cash_price if deal.has_price_range else deal.selling_price),
            "default_cash_price": str(deal.selling_price),
            "deposit_percent": str(deal.deposit_percent),
            "loan_multiplier": str(deal.loan_multiplier),
            "term_months": deal.term_months,
            "stock_status": deal.get_stock_status_display(),
            "is_lock_ready": deal.is_lock_ready,
            "condition": deal.get_condition_display(),
            "plans": _plan_payload(deal),
        }
        for deal in deals
    ]
    preferred_brand_names = ["Tecno", "Itel", "Samsung", "Redmi/Xiaomi"]
    deal_brand_names = [canonical_brand(deal.brand.name) for deal in deals]
    brand_names = ordered_brand_names([*preferred_brand_names, *deal_brand_names])
    if not brand_names:
        brand_names = ["Tecno", "Itel", "Redmi/Xiaomi"]

    brand_cards = []
    for name in brand_names:
        count = sum(1 for d in deals if canonical_brand(d.brand.name) == name)
        if not count:
            continue
        brand_cards.append({
            "name": name,
            "label": "Redmi" if name == "Redmi/Xiaomi" else name,
            "deal_count": count,
            "logo_url": brand_logo_url(BRAND_STATIC_LOGOS.get(name, "")),
        })
    form_error = ""

    if request.method == "POST":
        deal_id = request.POST.get("deal_id")
        selected_cash_price_raw = request.POST.get("selected_cash_price")
        term_months_raw = request.POST.get("term_months")
        try:
            deal_pk = int(deal_id or "")
        except (TypeError, ValueError):
            deal_pk = None
        deal = deals.filter(id=deal_pk).first() if deal_pk else None

        if not deal:
            form_error = "Select an available device deal before continuing."
        else:
            # The price is HQ-controlled: a tampered or stale value is rejected here,
            # never trusted from the browser.
            try:
                selected_cash_price = deal.allowed_cash_price(selected_cash_price_raw)
            except ValueError as exc:
                selected_cash_price = None
                form_error = str(exc)

            if selected_cash_price is None:
                form_error = form_error or "Enter a valid cash price."
            else:
                from core.commercial import ALLOWED_CONTRACT_TERMS, normalize_term_months

                try:
                    term_months = int(term_months_raw or deal.offered_terms()[-1])
                except (TypeError, ValueError):
                    term_months = 0
                try:
                    seen_version = int(request.POST.get("pricing_version") or deal.pricing_version)
                except (TypeError, ValueError):
                    seen_version = -1
                if term_months not in ALLOWED_CONTRACT_TERMS or term_months not in deal.offered_terms():
                    form_error = "Choose one of the plan lengths offered for this phone."
                elif seen_version != deal.pricing_version:
                    # HQ re-priced while the merchant was choosing: show the new offer first.
                    form_error = "HQ updated this phone's price. Check the new amounts with the customer, then continue."
                else:
                    term_months = normalize_term_months(term_months, for_new_contract=True)
                    previous_quote = dict(app.quote_snapshot or {})
                    app.apply_deal_selection(deal, selected_cash_price, term_months=term_months)
                    if previous_quote and previous_quote != app.quote_snapshot:
                        from core.models import AuditLog
                        AuditLog.objects.create(
                            user=request.user, action="application_requoted", object_type="FinancingApplication",
                            object_id=str(app.pk),
                            detail={"previous": previous_quote, "new": app.quote_snapshot},
                        )
                    app.status = "device_selection"
                    app.save(
                        update_fields=[
                            "deal",
                            "selected_cash_price",
                            "selected_deposit_percent",
                            "selected_loan_multiplier",
                            "term_months",
                            "calculated_total_loan",
                            "calculated_deposit_amount",
                            "calculated_monthly_payment",
                            "calculated_daily_payment",
                            "calculated_6_month_total",
                            "calculated_6_month_monthly",
                            "calculated_6_month_daily",
                            "calculated_3_month_total",
                            "calculated_3_month_monthly",
                            "calculated_3_month_daily",
                            "quote_snapshot",
                            "quote_pricing_version",
                            "quoted_at",
                            "status",
                        ]
                    )
                    if request.GET.get("save_exit") == "1":
                        messages.success(request, "Draft saved. Resume it from Home.")
                        return redirect("merchant_dashboard")
                    messages.success(request, "Phone deal selected.")
                    return redirect(merchant_next_step_after_deal_selection(app))

        messages.error(request, form_error)

    preferred = request.session.get("preferred_deal") or {}
    if app.deal_id or preferred.get("app") != app.id:
        preferred = {}
    return render(
        request,
        "applications/choose_device.html",
        {
            "preselect_deal": app.deal_id or preferred.get("deal") or "",
            "preselect_term": (app.term_months if app.deal_id else preferred.get("term")) or "",
            "app": app,
            "deals": deals,
            "deal_options": deal_options,
            "brand_names": brand_names,
            "brand_cards": brand_cards,
            "form_error": form_error,
        },
    )


@merchant_required
def choose_device_quote(request, app_id):
    """Server-calculated quote for the merchant offer card (deals.quote).

    Ownership is enforced by merchant_application; the price is validated by the
    offer's HQ rules, so the browser can only *ask* for a quote, never set one."""
    merchant_application(request, app_id)
    from deals.catalog import merchant_offer_queryset
    from deals.quote import quote_for_deal

    deal = merchant_offer_queryset().filter(pk=request.GET.get("deal")).first()
    if not deal:
        return JsonResponse({"ok": False, "error": "This phone is not available."}, status=404)
    try:
        price = deal.allowed_cash_price(request.GET.get("price") or None)
        term = int(request.GET.get("term") or deal.term_months)
    except (ValueError, TypeError) as exc:
        return JsonResponse({"ok": False, "error": str(exc) or "Invalid request."}, status=400)
    offer = quote_for_deal(deal, cash_price=price, term_months=term)
    if not offer.is_valid:
        return JsonResponse({"ok": False, "error": " ".join(offer.errors)}, status=400)
    data = offer.snapshot()
    data["term_saving"] = str(offer.term_saving)
    # Early settlement of a signed contract is calculated from that contract later;
    # it is never shown here as another amount the customer owes.
    return JsonResponse({"ok": True, "quote": data, "plans": _plan_payload(deal, price)})


@merchant_required
def kyc_capture(request, app_id):
    app = merchant_application(request, app_id)
    blocked = redirect_if_deal_required(request, app)
    if blocked:
        return blocked

    if request.method == "POST":
        form = KYCForm(request.POST, request.FILES, instance=app)
        processed = {}
        if form.is_valid():
            for field_name in KYC_IMAGE_FIELDS:
                uploaded = request.FILES.get(field_name)
                if uploaded:
                    try:
                        processed[field_name] = process_kyc_upload(uploaded, field_name)
                    except KYCImageError as exc:
                        form.add_error(field_name if field_name in form.fields else None, str(exc))
        if form.is_valid():
            app = form.save(commit=False)
            for field_name, processed_file in processed.items():
                setattr(app, field_name, processed_file)
            app.save()
            app.refresh_from_db()
            evidence_problems = kyc_evidence_problems(app)
            if not evidence_problems:
                app.status = "kyc"
                app.save(update_fields=["status"])
                next_url = (
                    merchant_application_continue_url(app)
                    if app.deal_id
                    else reverse("location_details", args=[app.id])
                )
                logger.info(
                    "KYC submit app_id=%s missing=[] submit_enabled=True next=%s",
                    app.id,
                    next_url,
                )
                messages.success(request, "KYC saved.")
                return redirect(next_url)
            missing = evidence_problems
            logger.info(
                "KYC submit incomplete app_id=%s missing=%s submit_enabled=False",
                app.id,
                missing,
            )
            messages.error(request, "Check the photos. " + ", ".join(evidence_problems) + ".")
        else:
            app.refresh_from_db()
            missing = kyc_missing_image_labels(app)
            if missing:
                logger.info(
                    "KYC submit validation failed app_id=%s missing=%s",
                    app.id,
                    missing,
                )
                messages.error(request, f"Missing: {', '.join(missing)}")
    else:
        form = KYCForm(instance=app)

    app.refresh_from_db()
    kyc_complete = kyc_images_complete(app)
    flags = kyc_completion_flags(app)
    logger.info(
        "KYC review render app_id=%s has_selfie=%s has_id_front=%s has_id_back=%s submit_enabled=%s",
        app.id,
        flags["customer_face_image"],
        flags["id_front_image"],
        flags["id_back_image"],
        kyc_complete,
    )
    from integrations.didit import KYC_STATUS_DISPLAY

    return render(
        request,
        "applications/kyc.html",
        {
            "app": app,
            "form": form,
            "kyc_complete": kyc_complete,
            "kyc_missing_labels": kyc_missing_image_labels(app),
            "kyc_status_label": KYC_STATUS_DISPLAY.get(app.kyc_status, "Not Started"),
            **_didit_ui(),
        },
    )


@merchant_required
@require_POST
def kyc_save_image(request, app_id):
    app = merchant_application(request, app_id)
    field_name = (request.POST.get("field") or "").strip()
    if field_name not in KYC_IMAGE_FIELDS:
        return JsonResponse({"error": "Invalid image field."}, status=400)

    uploaded_file = request.FILES.get("image")
    if not uploaded_file:
        return JsonResponse({"error": "No image uploaded."}, status=400)

    # Content is checked by decoding it (process_kyc_upload); the browser's
    # content-type is only a hint and is not trusted.
    try:
        processed = process_kyc_upload(uploaded_file, field_name)
    except KYCImageError as exc:
        logger.info("KYC photo rejected app_id=%s field=%s", app.id, field_name)
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    # A late response from an older retake must not replace a newer one.
    try:
        capture_seq = int(request.POST.get("capture_seq") or 0)
    except ValueError:
        capture_seq = 0
    if capture_seq:
        from django.core.cache import cache

        seq_key = f"kyc-seq:{app.pk}:{field_name}"
        latest = cache.get(seq_key) or 0
        if capture_seq < latest:
            return JsonResponse({"ok": False, "stale": True, "error": "A newer photo was already saved."}, status=409)
        cache.set(seq_key, capture_seq, 6 * 3600)
    previous = getattr(app, field_name)
    previous_name = previous.name if previous else ""
    setattr(app, field_name, processed)
    app.save(update_fields=[field_name])
    image = getattr(app, field_name)
    if not stored_file_exists(image):
        logger.warning("KYC upload did not persist app_id=%s field=%s", app.id, field_name)
        # Keep the previous photo until the replacement really exists.
        setattr(app, field_name, previous_name or None)
        app.save(update_fields=[field_name])
        return JsonResponse({"ok": False, "error": "Photo did not save. Keep this screen open and tap Retry."}, status=500)

    relative_url = image.url
    media_url = request.build_absolute_uri(relative_url)
    logger.info("KYC photo saved app_id=%s field=%s", app.id, field_name)
    preview_version = str(int(time.time() * 1000))
    return JsonResponse({
        "ok": True,
        "capture_seq": capture_seq,
        "width": image.width,
        "height": image.height,
        "field": field_name,
        "url": media_url,
        "relative_url": relative_url,
        "absolute_url": media_url,
        "preview_version": preview_version,
        "preview_url": f"{media_url}?v={preview_version}",
    })


@merchant_required
def location_details(request, app_id):
    app = merchant_application(request, app_id)
    blocked = redirect_if_kyc_required(request, app)
    if blocked:
        return blocked

    if request.method == "POST":
        form = LocationNextOfKinForm(request.POST, request.FILES, instance=app)
        if form.is_valid():
            app = form.save(commit=False)
            app.location = app.precise_location
            app.status = "location_details"
            app.save()
            if request.GET.get("save_exit") == "1":
                messages.success(request, "Draft saved. Resume it from Home.")
                return redirect("merchant_dashboard")
            messages.success(request, "Location saved.")
            return redirect("work_details", app_id=app.id)
    else:
        form = LocationNextOfKinForm(instance=app)

    return render(
        request,
        "applications/location.html",
        {
            "app": app,
            "form": form,
            "geography_data": form.directory,
        },
    )


@merchant_required
def work_details(request, app_id):
    app = merchant_application(request, app_id)
    blocked = redirect_if_kyc_required(request, app)
    if blocked:
        return blocked

    if request.method == "POST":
        form = WorkProofForm(request.POST, request.FILES, instance=app)
        if form.is_valid():
            app = form.save(commit=False)
            app.status = "work_details"
            app.save()
            if request.GET.get("save_exit") == "1":
                messages.success(request, "Draft saved. Resume it from Home.")
                return redirect("merchant_dashboard")
            messages.success(request, "Work details saved.")
            return redirect("application_review", app_id=app.id)
    else:
        form = WorkProofForm(instance=app)

    return render(request, "applications/work.html", {"app": app, "form": form})


@merchant_required
def signature(request, app_id):
    app = merchant_application(request, app_id)

    if request.method == "POST" and request.POST.get("save_signature"):
        if request.POST.get("agreed_to_terms") != "on":
            messages.error(request, "Customer confirms and agrees to the TengaSale contract terms.")
            return redirect("signature", app_id=app.id)
        form = SignatureCaptureForm(request.POST)
        if form.is_valid():
            app.signature_image.save(form.signature_file.name, form.signature_file, save=False)
            app.agreed_to_terms = True
            app.status = "signature"
            app.save(update_fields=["signature_image", "agreed_to_terms", "status"])
            sig = app.signature_image
            logger.info(
                "Signature saved app_id=%s url=%s name=%s",
                app.id,
                sig.url if sig else "",
                sig.name if sig else "",
            )
            messages.success(request, "Signature saved.")
            return redirect("application_review", app_id=app.id)
        messages.error(request, "Could not save signature. Please try again.")

    return render(request, "applications/signature.html", {"app": app})


@merchant_required
def application_review(request, app_id):
    app = merchant_application(request, app_id)
    blocked = redirect_if_deal_required(request, app)
    if blocked:
        return blocked

    if request.method == "POST":
        if not application_has_complete_deal(app):
            messages.error(request, "Select a phone deal before submitting.")
            return redirect("choose_device", app_id=app.id)
        if not app.signature_image:
            messages.warning(request, "Capture the customer signature before submitting.")
            return redirect("signature", app_id=app.id)
        missing = []
        required_pairs = [
            ("customer_name", "Customer name"),
            ("customer_phone", "Phone number"),
            ("national_id", "National ID"),
            ("date_of_birth", "Date of birth"),
            ("gender", "Gender"),
            ("district", "District"),
            ("traditional_authority", "Traditional Authority / Area"),
            ("work_description", "Work / income answers"),
        ]
        for field_name, label in required_pairs:
            if not getattr(app, field_name, None):
                missing.append(label)
        # Final submission needs evidence that really opens and decodes.
        missing.extend(kyc_evidence_problems(app))
        if not location_step_complete(app):
            missing.append("Location")
        if not work_step_complete(app):
            missing.append("Work / income answers")
        if missing:
            messages.error(request, "Complete before submission: " + ", ".join(dict.fromkeys(missing)) + ".")
            return redirect("application_review", app_id=app.id)
        form = SignatureForm(request.POST, instance=app)
        if form.is_valid():
            app = form.save(commit=False)
            if form.signature_file:
                app.signature_image.save(form.signature_file.name, form.signature_file, save=False)
            app.save(update_fields=["signature_image", "agreed_to_terms"])
            app.submit()
            messages.success(request, "Application submitted.")
            return redirect("application_submitted", app_id=app.id)
    else:
        form = SignatureForm(instance=app)

    return render(request, "applications/review.html", {"app": app, "form": form})


@merchant_required
def capture_imei(request, app_id):
    """Post-approval device match: recognise the phone, then bind it safely.

    The server re-runs recognition, variant match, duplicate checks and the
    approved-deal check on every POST, whatever the browser showed before.
    """
    from applications.services import device_recognition as dr

    app = merchant_application(request, app_id)
    if app.status not in dr.BINDABLE_STATUSES:
        messages.warning(request, "The phone is matched after the application is approved.")
        return redirect(app.get_continue_url())

    ctx = {
        "app": app,
        "page_heading": "Match phone",
        "expected": dr.expected_from_deal(app.deal),
        "variant_choices": dr.variant_choices_for(app.deal),
        "support_url": _safe_reverse("ticket_create"),
    }

    if request.method == "POST":
        locking_provider = (request.POST.get("locking_provider") or "").strip()
        lock_status = (request.POST.get("locking_confirmation_status") or "").strip()
        storage = request.POST.get("confirmed_storage_gb") or None
        try:
            storage = int(storage) if storage else None
        except (TypeError, ValueError):
            storage = None
        # Keep typed values (never echoed back in full anywhere but the field itself).
        ctx["entered_imei1"] = (request.POST.get("imei_number") or "").strip()[:24]
        ctx["entered_imei2"] = (request.POST.get("imei_number_2") or "").strip()[:24]
        ctx["confirmed_storage_gb"] = storage
        ctx["form_locking_provider"] = locking_provider
        ctx["form_lock_status"] = lock_status
        try:
            rec = dr.bind_device(
                app,
                imei1=request.POST.get("imei_number"),
                imei2=request.POST.get("imei_number_2"),
                seen_deal_id=request.POST.get("deal_id") or None,
                confirmed_storage_gb=storage,
                merchant_confirmed=request.POST.get("merchant_confirmed") == "1",
            )
        except dr.BindingRefused as refused:
            if refused.status in (dr.CONFIRM_VARIANT, dr.MISMATCH):
                rec = dr.recognise(
                    request.POST.get("imei_number"), request.POST.get("imei_number_2"),
                    deal=app.deal, confirmed_storage_gb=storage,
                    exclude_application_id=app.pk, check_duplicates=False,
                )
                ctx["recognition"] = rec.to_public_dict()
            else:
                ctx["recognition"] = {"status": refused.status, "message": refused.message}
            return render(request, "applications/capture_imei.html", ctx, status=200)

        ctx["recognition"] = rec.to_public_dict()
        if not locking_provider:
            ctx["lock_error"] = "Choose the locking provider."
            return render(request, "applications/capture_imei.html", ctx)
        if lock_status != FinancingApplication.LOCK_STATUS_CONFIRMED:
            ctx["lock_error"] = "Confirm the device lock before continuing."
            return render(request, "applications/capture_imei.html", ctx)
        app.device_serial_number = (request.POST.get("device_serial_number") or "").strip()[:80]
        app.locking_provider = locking_provider
        app.locking_confirmation_status = lock_status
        app.status = "device_locked"
        app.save(update_fields=["device_serial_number", "locking_provider", "locking_confirmation_status", "status"])
        messages.success(request, "Phone matched.")
        return redirect("contract_terms", app_id=app.id)

    return render(request, "applications/capture_imei.html", ctx)


def _didit_ui():
    from applications.kyc_gates import didit_ui_context

    return didit_ui_context()


def _safe_reverse(name, *args):
    from django.urls import NoReverseMatch

    try:
        return reverse(name, args=args)
    except NoReverseMatch:
        return ""


@merchant_required
def application_submitted(request, app_id):
    app = get_object_or_404(
        FinancingApplication.objects.select_related("created_by", "claimed_by"),
        id=app_id,
        created_by=request.user,
    )
    return render(
        request,
        "applications/submitted.html",
        {
            "app": app,
            **business_hours_context(),
        },
    )


@merchant_required
def application_corrections(request, app_id):
    app = get_object_or_404(
        FinancingApplication.objects.select_related("created_by", "claimed_by", "reviewed_by"),
        id=app_id,
        created_by=request.user,
    )
    corrections = [
        {
            "label": correction.label,
            "note": correction.note,
            "url": app.get_correction_url_for_field(correction.field_name),
        }
        for correction in app.active_corrections()
    ]
    return render(
        request,
        "applications/corrections.html",
        {
            "app": app,
            "correction_labels": app.correction_field_labels(),
            "corrections": corrections,
            "edit_url": app.get_correction_start_url(),
        },
    )


@merchant_required
def application_detail(request, app_id):
    app = get_object_or_404(
        FinancingApplication.objects.select_related("deal", "contract", "created_by", "claimed_by", "reviewed_by"),
        id=app_id,
    )

    if not user_can_view_application(request.user, app):
        raise PermissionDenied

    # Statuses where merchant has an action to take (show continue button)
    incomplete_statuses = {
        "draft",
        "started",
        "customer_details",
        "device_selection",
        "kyc",
        "kyc_capture",
        "location_details",
        "work_details",
        "signature",
        "correction_requested",
        "sent_back",
        "approved_pending_device_lock",
        "device_locked",
        "imei_required",
    }

    # Post-approval statuses also need a continue/next-step action
    post_approval_statuses = {
        "approved",
        "approved_pending_device_lock",
        "device_locked",
        "contract_terms",
        "contract_signature",
        "imei_entry",
        "contract_creating",
        "warranty_check",
        "locking",
        "deposit_pending",
    }

    # Label describing the next required action after approval
    _post_approval_labels = {
        "approved": "Enter IMEI & lock device",
        "approved_pending_device_lock": "Enter IMEI & lock device",
        "device_locked": "Generate final contract",
        "contract_terms": "Review and accept contract terms",
        "contract_signature": "Sign the contract",
        "imei_entry": "Enter device IMEI",
        "contract_creating": "Contract is being created",
        "warranty_check": "Warranty check in progress",
        "locking": "Device lock in progress",
        "deposit_pending": "Deposit payment pending",
    }

    show_continue = app.status in incomplete_statuses or app.status in post_approval_statuses
    is_post_approval = app.status in post_approval_statuses
    next_step_label = _post_approval_labels.get(app.status, "")

    if app.is_read_only_record:
        return render(
            request,
            "applications/read_only_detail.html",
            {
                "app": app,
                "back_url": reverse("rejected_applications") if app.status in {"rejected", "cancelled"} else reverse("completed_applications"),
                "back_label": "Back",
            },
        )

    return render(
        request,
        "applications/detail.html",
        {
            "app": app,
            "is_incomplete": app.status in incomplete_statuses,
            "show_continue": show_continue,
            "is_post_approval": is_post_approval,
            "is_read_only_completed": app.is_read_only_record,
            "next_step_label": next_step_label,
            "journey": journey(app),
        },
    )


@merchant_required
def filtered_application_queryset(request, statuses):
    apps = FinancingApplication.objects.select_related("claimed_by", "contract").filter(
        created_by=request.user,
        status__in=statuses,
    )
    query = (request.GET.get("q") or "").strip()
    if query:
        apps = apps.filter(
            Q(customer_name__icontains=query)
            | Q(national_id__icontains=query)
            | Q(customer_phone__icontains=query)
            | Q(application_number__icontains=query)
            | Q(imei_number__icontains=query)
            | Q(contract__contract_number__icontains=query)
        )
    return apps.order_by("-created_at"), query


REVIEW_STATUSES = ["submitted", "pending_review", "resubmitted", "under_review"]
CORRECTION_STATUSES = ["correction_requested", "sent_back"]
APPROVED_STATUSES = [
    "approved", "approved_pending_device_lock", "imei_required", "device_locked", "contract_terms",
    "contract_signature", "imei_entry", "contract_creating", "warranty_check", "locking", "deposit_pending",
]
COMPLETED_STATUSES = ["contract_complete", "completed", "active_contract"]
CLOSED_STATUSES = ["rejected", "cancelled"]
LIST_PAGE_SIZE = 20


def _application_tabs(request, drafts_only):
    from django.db.models import Count

    mine = FinancingApplication.objects.filter(created_by=request.user)
    by_status = dict(mine.order_by().values_list("status").annotate(n=Count("pk")))
    drafts = saved_drafts(mine).count()
    submitted = sum(n for s, n in by_status.items() if s not in MERCHANT_DRAFT_STATUSES)
    route = request.resolver_match.url_name

    def tab(label, name, count, *, suffix="", current=None):
        return {"label": label, "url": reverse(name) + suffix, "count": count,
                "current": route == name if current is None else current}

    def total(statuses):
        return sum(by_status.get(s, 0) for s in statuses)

    return [
        tab("All", "all_applications", drafts + submitted),
        tab("Drafts", "active_applications", drafts, suffix="?view=drafts", current=drafts_only),
        tab("Active", "active_applications", total(ACTIVE_STATUSES), current=route == "active_applications" and not drafts_only),
        tab("Follow-ups", "needs_edit_applications", total(CORRECTION_STATUSES)),
        tab("In review", "pending_applications", total(REVIEW_STATUSES)),
        tab("Approved", "approved_applications", total(APPROVED_STATUSES)),
        tab("Completed", "completed_applications", total(COMPLETED_STATUSES)),
        tab("Declined", "rejected_applications", total(CLOSED_STATUSES)),
    ]


@merchant_required
def application_list(request, title, explanation, statuses, *, drafts_only=False):
    from urllib.parse import urlencode

    from django.core.paginator import Paginator

    apps, query = filtered_application_queryset(request, statuses)
    if drafts_only:
        apps = saved_drafts(apps)
    page = Paginator(apps, LIST_PAGE_SIZE).get_page(request.GET.get("page"))
    keep = {k: v for k, v in (("view", "drafts" if drafts_only else ""), ("q", query)) if v}
    return render(
        request,
        "applications/list.html",
        {"apps": page.object_list, "page": page, "pager_query": urlencode(keep), "title": title,
         "explanation": explanation, "query": query, "drafts_only": drafts_only,
         "app_tabs": _application_tabs(request, drafts_only)},
    )


@merchant_required
def all_applications(request):
    """One search across every stage: name, phone, national ID, application, contract or IMEI."""
    statuses = {value for value, _label in FinancingApplication._meta.get_field("status").choices}
    return application_list(request, "Applications", "", statuses - {"draft", "started"})


@merchant_required
def active_applications(request):
    if request.GET.get("view") == "drafts":
        return application_list(request, "Drafts", "", MERCHANT_DRAFT_STATUSES, drafts_only=True)
    return application_list(
        request,
        "Active",
        "Applications that are still moving.",
        ACTIVE_STATUSES,
    )


@merchant_required
def pending_applications(request):
    return application_list(
        request,
        "Pending Review",
        "Submitted applications waiting for underwriter review.",
        ["submitted", "pending_review", "resubmitted", "under_review"],
    )


@merchant_required
def needs_edit_applications(request):
    return application_list(
        request,
        "Needs Edit",
        "Applications returned by underwriting for correction.",
        ["correction_requested", "sent_back"],
    )


@merchant_required
def approved_applications(request):
    return application_list(
        request,
        "Approved",
        "Approved applications ready for contract completion.",
        APPROVED_STATUSES,
    )


@merchant_required
def completed_applications(request):
    return application_list(
        request,
        "Completed",
        "Completed TengaSale contracts and delivered devices.",
        ["contract_complete", "completed", "active_contract"],
    )


@merchant_required
def rejected_applications(request):
    return application_list(
        request,
        "Archived & Rejected",
        "Applications that were rejected or archived.",
        ["rejected", "cancelled"],
    )


# ---------------------------------------------------------------------------
# Secure customer correction portal (Part B)
# ---------------------------------------------------------------------------

EDITABLE_FIELD_MAP = {
    "full_name": ("customer_name", "Customer Full Name"),
    "national_id": ("national_id", "National ID"),
    "primary_phone": ("customer_phone", "Primary Phone"),
    "occupation": ("occupation", "Occupation"),
    "income_band": ("income_band", "Income Band"),
    "income_source": ("income_source", "Income Source"),
    "region": ("region", "Region"),
    "district": ("district", "District"),
    "traditional_authority": ("traditional_authority", "Traditional Authority"),
    "gps_location": ("gps_coordinates", "GPS Location"),
    "guarantor_name": ("next_of_kin_1_name", "Guarantor / NOK Name"),
    "guarantor_phone": ("next_of_kin_1_phone", "Guarantor / NOK Phone"),
    "neighbour_name": ("next_of_kin_2_name", "Neighbour / NOK Name"),
    "neighbour_phone": ("next_of_kin_2_phone", "Neighbour / NOK Phone"),
    "company_contact_name": ("proof_contact_name", "Company Contact Name"),
    "company_contact_phone": ("proof_contact_phone", "Company Contact Phone"),
    "income_source_description": ("work_description", "Income Description"),
}


def customer_field_correction(request, token):
    """
    Secure customer self-correction portal.
    Token must be non-expired. Only marked fields are shown/editable.
    No internal data (scoring, audit logs, commissions) is exposed.
    """
    from django.utils import timezone
    from core.models import AuditLog

    try:
        token_obj = ApplicationCorrectionToken.objects.select_related("application").get(token=token)
    except ApplicationCorrectionToken.DoesNotExist:
        return render(request, "applications/correction_invalid.html", {"reason": "invalid"}, status=404)

    if not token_obj.is_valid:
        return render(request, "applications/correction_invalid.html", {"reason": "expired"}, status=410)

    app = token_obj.application

    marked_reviews = ApplicationFieldReview.objects.filter(
        application=app,
        status=ApplicationFieldReview.STATUS_MARKED,
    ).order_by("section", "field_key")

    if not marked_reviews.exists():
        return render(request, "applications/correction_invalid.html", {"reason": "no_fields"})

    # Build list of editable fields (from marked reviews only, filtered to known safe field map)
    editable = []
    for review in marked_reviews:
        field_info = EDITABLE_FIELD_MAP.get(review.field_key)
        if field_info:
            model_field, label = field_info
            editable.append({
                "review": review,
                "field_key": review.field_key,
                "model_field": model_field,
                "label": label,
                "reason": review.get_reason_display(),
                "comment": review.comment,
                "current_value": getattr(app, model_field, "") or "",
            })

    if request.method == "POST":
        updated_fields = []
        for item in editable:
            new_val = request.POST.get(item["field_key"], "").strip()
            if new_val and new_val != str(item["current_value"]):
                setattr(app, item["model_field"], new_val)
                updated_fields.append(item["field_key"])
                item["review"].status = ApplicationFieldReview.STATUS_CUSTOMER_UPDATED
                item["review"].save(update_fields=["status", "updated_at"])

        if updated_fields:
            app.save(update_fields=[EDITABLE_FIELD_MAP[f][0] for f in updated_fields])
            token_obj.mark_used()

            AuditLog.objects.create(
                user=None,
                action=AuditLog.ACTION_KYC_CHANGE,
                object_type="FinancingApplication",
                object_id=str(app.id),
                detail={"fields_updated": updated_fields, "token": token[:8] + "..."},
            )

        return render(request, "applications/correction_success.html", {
            "app_number": app.application_number,
            "updated_count": len(updated_fields),
        })

    # Safe context — never expose scoring, commissions, internal notes
    return render(request, "applications/correction_form.html", {
        "app_number": app.application_number,
        "editable_fields": editable,
        "token": token,
        "expires_at": token_obj.expires_at,
    })


@merchant_required
@require_POST
def verify_imei_ajax(request, app_id):
    """Optional "Scan phone" lookup. Never binds, never returns provider text
    or a full identifier, never reveals configuration."""
    from applications.services import device_recognition as dr

    app = get_object_or_404(FinancingApplication, id=app_id, created_by=request.user)
    storage = request.POST.get("confirmed_storage_gb") or None
    try:
        storage = int(storage) if storage else None
    except (TypeError, ValueError):
        storage = None
    rec = dr.recognise(
        request.POST.get("imei", ""), request.POST.get("imei2", ""),
        deal=app.deal, confirmed_storage_gb=storage, exclude_application_id=app.pk,
    )
    return JsonResponse(rec.to_public_dict())
