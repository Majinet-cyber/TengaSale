"""Website views — public-facing pages for /site/."""
import hashlib
import logging
import os

from django.conf import settings
from django.core.cache import cache
from django.core.mail import EmailMessage
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from geography.data import MALAWI_DISTRICTS

from .forms import WebsiteEnquiryForm


logger = logging.getLogger(__name__)


def _public_offer(deal):
    """Landing JSON for one published offer, priced by the shared quote service.
    Only the offer's real schedule is shown: no derived cadences, and a
    deliberate zero deposit stays zero."""
    from decimal import Decimal

    from deals.catalog import offer_payload

    payload = offer_payload(deal)
    quote = payload["quote"]
    installment = Decimal(quote["installment"])
    final = Decimal(quote["final_installment"])
    return {
        "id": deal.pk,
        "version": payload["pricing_version"],
        "is_demo": False,
        "brand": payload["brand"],
        "brand_display": payload["brand_display"],
        "name": payload["display_name"],
        "spec": payload["spec_label"] or payload["specs"],
        "condition": payload["condition"],
        "cash_price": int(Decimal(quote["cash_price"])),
        "deposit": int(Decimal(quote["deposit"])),
        "payments": {quote["frequency"]: int(installment)} if installment > 0 else {},
        "frequency": quote["frequency"],
        "installment": int(installment),
        "final_installment": int(final) if final != installment else None,
        "installment_count": quote["installment_count"],
        "term_months": quote["term_months"],
        "total": int(Decimal(quote["total_payable"])),
        "plan": f"{quote['term_months']} months · {quote['installment_count']} {quote['frequency']} payments",
        "status": payload["stock_status"],
        "logo": payload["brand_logo_url"],
        "image": payload["photo_url"],
        "image_srcset": payload["photo_srcset"],
        "image_alt": payload["photo_alt"],
        "image_width": payload["photo_width"],
        "image_height": payload["photo_height"],
        "image_note": "" if payload["photo_url"] else "Photo not yet available.",
    }


CATALOGUE_SNAPSHOT_KEY = "website:public-catalogue:last-good"
# A last-good catalogue is only shown for a short time after a failed read, and
# always with its check time. Prices are re-checked when an enquiry is sent.
CATALOGUE_SNAPSHOT_MAX_AGE = 30 * 60

CATALOGUE_OK = "ok"
CATALOGUE_EMPTY = "empty"
CATALOGUE_STALE = "stale"
CATALOGUE_ERROR = "error"


def _read_public_catalogue():
    """One read of the published catalogue. A single bad row is skipped and
    logged instead of hiding every phone."""
    from deals.catalog import public_offers

    offers = []
    for deal in public_offers():
        try:
            offers.append(_public_offer(deal))
        except Exception:
            logger.exception("Public catalogue: skipped offer %s", getattr(deal, "pk", "?"))
    return offers


def _load_public_catalogue():
    """Return (offers, state, checked_at).

    Root cause of the intermittent "deals unavailable" page: persistent database
    connections (conn_max_age=600) were reused after the database side had
    closed them, so the first query after an idle spell raised, and the old code
    turned *any* exception into an empty list, which the page showed as "phones
    are being updated". Connections are now health-checked (CONN_HEALTH_CHECKS),
    a dropped connection is retried once on a fresh connection, and a failed read
    is reported as a failure, never as an empty catalogue."""
    from django.db import InterfaceError, OperationalError, close_old_connections, connection

    offers = None
    for attempt in range(2):
        try:
            offers = _read_public_catalogue()
            break
        except (OperationalError, InterfaceError):
            logger.warning("Public catalogue: database connection failed (attempt %s)", attempt + 1, exc_info=True)
            try:
                connection.close()
            except Exception:
                pass
            close_old_connections()
        except Exception:
            logger.exception("Could not load the public phone catalogue")
            break

    now = timezone.now()
    if offers is not None:
        cache.set(CATALOGUE_SNAPSHOT_KEY, {"offers": offers, "checked_at": now.isoformat()}, CATALOGUE_SNAPSHOT_MAX_AGE)
        return offers, (CATALOGUE_OK if offers else CATALOGUE_EMPTY), now

    snapshot = cache.get(CATALOGUE_SNAPSHOT_KEY)
    if snapshot and snapshot.get("offers"):
        from datetime import datetime

        checked_at = datetime.fromisoformat(snapshot["checked_at"])
        if (now - checked_at).total_seconds() <= CATALOGUE_SNAPSHOT_MAX_AGE:
            return snapshot["offers"], CATALOGUE_STALE, checked_at
    return [], CATALOGUE_ERROR, None


def _get_public_phone_offers():
    """Every published, sellable offer from the shared catalogue. Never invented
    plans: an empty catalogue shows an honest empty state instead."""
    return _load_public_catalogue()[0]


def invalidate_public_catalogue_snapshot():
    cache.delete(CATALOGUE_SNAPSHOT_KEY)


def _hero_offer(offers):
    """The hero shows a real catalogue handset: prefer a complete portrait product photo."""
    with_photo = [o for o in offers if o["image"]]
    portrait = [o for o in with_photo if o["image_height"] >= o["image_width"]]
    return (portrait or with_photo or [None])[0]


def _public_brands(offers):
    """The fixed brand row (itel, TECNO, Samsung) with each brand's live offer
    count. A brand with nothing on sale keeps its tab and offers an enquiry."""
    from deals.brand_utils import brand_display_name, get_brand_logo

    counts = {}
    for offer in offers:
        counts[offer["brand"]] = counts.get(offer["brand"], 0) + 1
    row = [{"key": key, "label": brand_display_name(key), "logo": get_brand_logo(key), "count": counts.get(key, 0)}
           for key in PUBLIC_BRAND_ROW]
    for key, count in counts.items():  # any other published brand still appears
        if key not in PUBLIC_BRAND_ROW:
            row.append({"key": key, "label": brand_display_name(key), "logo": get_brand_logo(key), "count": count})
    return row


def selected_offer_summary(offer_id, version=None):
    """Server-side revalidation of an offer a visitor selected on the public site.
    Returns None when the offer is no longer sellable."""
    from deals.catalog import public_offers

    try:
        wanted = int(offer_id)
    except (TypeError, ValueError):
        return None
    deal = next((d for d in public_offers() if d.pk == wanted), None)
    if deal is None:
        return None
    offer = _public_offer(deal)
    unit = {"daily": "day", "weekly": "week", "monthly": "month"}.get(offer["frequency"], offer["frequency"])
    summary = (
        f"Deposit MWK {offer['deposit']:,} · MWK {offer['installment']:,} per {unit} · "
        f"{offer['installment_count']} payments · total MWK {offer['total']:,}"
    )
    changed = version not in (None, "") and str(version) != str(offer["version"])
    return {**offer, "summary": summary, "changed": changed}


# One verified record per country (master brief, landing correction §3).
# World Bank World Development Indicators, 2024, as published (rounded):
#   IT.NET.USER.ZS  individuals using the internet, % of population
#   EG.ELC.ACCS.ZS  access to electricity, % of population
# "Without electricity" is calculated (100 - access). Both are population shares
# and separate indicators. Statuses are Tenga's public status, not data.
# Map coordinates follow the map's projection (see tools/build_africa_map.py):
# x = (lon - MAP_LON0) * MAP_SCALE, y = (MAP_LAT0 - lat) * MAP_SCALE. The map shows all of Africa.
MAP_LON0, MAP_LAT0, MAP_SCALE = -19.0, 38.5, 7.0
MARKETS = [
    {"key": "malawi", "code": "MWI", "name": "Malawi", "status": "Live now", "live": True,
     "internet": 19, "electricity": 15.6, "year": 2024, "lon": 33.75, "lat": -13.9, "label_x": 427, "label_y": 333,
     "source": "https://data.worldbank.org/country/malawi",
     "note": "About 1 in 5 people used the internet in 2024, and about 1 in 6 had electricity.",
     "copy": "Tenga is open in Malawi. Choose a phone and apply with a Tenga merchant."},
    {"key": "zambia", "code": "ZMB", "name": "Zambia", "status": "Next", "live": False,
     "internet": 17, "electricity": 53.6, "year": 2024, "lon": 27.4, "lat": -14.4, "label_x": 161, "label_y": 368,
     "source": "https://data.worldbank.org/country/zambia",
     "note": "Just over half the population had access to electricity in 2024.",
     "copy": "Zambia is the next market we are preparing. Applications are not open yet."},
    {"key": "zimbabwe", "code": "ZWE", "name": "Zimbabwe", "status": "Planned", "live": False,
     "internet": 42, "electricity": 62.0, "year": 2024, "lon": 29.9, "lat": -19.0, "label_x": 175, "label_y": 417,
     "source": "https://data.worldbank.org/?locations=ZW",
     "note": "38% of people lived without access to electricity in 2024.",
     "copy": "Zimbabwe is a planned market. There is no launch date yet."},
    {"key": "kenya", "code": "KEN", "name": "Kenya", "status": "Exploring", "live": False,
     "internet": 35, "electricity": 77.0, "year": 2024, "lon": 37.55, "lat": 0.4, "label_x": 483, "label_y": 249,
     "source": "https://data.worldbank.org/country/Kenya",
     "note": "About 1 in 3 people used the internet in 2024.",
     "copy": "We are exploring Kenya. There is no launch date and no applications."},
]
for _m in MARKETS:
    _m["without_electricity"] = round(100 - _m["electricity"], 1)
    _m["x"] = round((_m["lon"] - MAP_LON0) * MAP_SCALE, 1)
    _m["y"] = round((MAP_LAT0 - _m["lat"]) * MAP_SCALE, 1)

MAP_SOURCE = "Boundaries: Natural Earth (public domain). Data: World Bank WDI, 2024."
MAP_SOURCES = [
    ("Internet use (IT.NET.USER.ZS)", "https://data.worldbank.org/indicator/IT.NET.USER.ZS"),
    ("Access to electricity (EG.ELC.ACCS.ZS)", "https://data.worldbank.org/indicator/EG.ELC.ACCS.ZS"),
    ("Natural Earth boundaries", "https://www.naturalearthdata.com/"),
]

# "Why Tenga" facts. Separate indicators with their own sources and dates.
# Two dated facts beside the Why Tenga story. Coverage, internet use and
# electricity access are different indicators; each fact names its own source.
WHY_FACTS = [
    {"figure": "About 4 in 5", "caption": "people in Malawi lived within mobile broadband coverage but did not use mobile internet.",
     "source": "gsma", "cite": "GSMA, 2026"},
    {"figure": "About 1 in 4", "caption": "people in Malawi had access to electricity, including off-grid sources (25.9%).",
     "source": "worldbank", "cite": "World Bank, May 2026"},
]
WHY_SOURCES = {
    "gsma": ("GSMA, Malawi mobile internet findings, 2026",
             "https://www.gsma.com/newsroom/press-release/80-of-malawians-remain-offline-despite-coverage-new-gsma-report-highlights-path-to-inclusive-digital-access-and-mwk-1-1-trillion-growth/"),
    "worldbank": ("World Bank, Malawi electricity access feature, 13 May 2026 (25.9% access including grid and off-grid)",
                  "https://www.worldbank.org/en/news/feature/2026/05/13/in-malawi-expanded-electricity-access-is-improving-livelihood-and-creating-business-opportunities"),
}

# The public brand row always shows these, whatever is in stock (HQ still decides
# what is sold). Order: itel, TECNO, Samsung.
PUBLIC_BRAND_ROW = ("Itel", "Tecno", "Samsung")


def _get_landing_stats():
    """Return cached landing page stats dict. Cached for 1 hour. Safe if models are empty."""
    cached = cache.get("landing_stats")
    if cached is not None:
        return cached

    stats = {
        "total_contracts": 0,
        "total_disbursed": 0,
        "total_customers": 0,
        "total_disbursed_formatted": "MWK 0",
    }

    try:
        from portal.models import PaymentContract
        stats["total_contracts"] = PaymentContract.objects.filter(
            deposit_paid=True
        ).count()
    except Exception:
        pass

    try:
        from portal.models import PaymentTransaction
        from django.db.models import Sum
        total = PaymentTransaction.objects.filter(
            status="confirmed"
        ).aggregate(s=Sum("amount"))["s"] or 0
        stats["total_disbursed"] = int(total)
        if total >= 1_000_000:
            stats["total_disbursed_formatted"] = f"MWK {total / 1_000_000:.1f}M"
        elif total >= 1_000:
            stats["total_disbursed_formatted"] = f"MWK {total:,.0f}"
        else:
            stats["total_disbursed_formatted"] = "MWK 0"
    except Exception:
        pass

    try:
        from financing.models import Customer
        stats["total_customers"] = Customer.objects.count()
    except Exception:
        pass

    if stats["total_customers"] == 0:
        try:
            from portal.models import PaymentContract
            stats["total_customers"] = PaymentContract.objects.count()
        except Exception:
            pass

    cache.set("landing_stats", stats, 3600)
    return stats


def _landing_context(request, *, section="", support_form=None):
    initial_category = request.GET.get("category", "")
    valid_categories = {value for value, _label in WebsiteEnquiryForm.CATEGORY_CHOICES}
    if support_form is None:
        initial = {"category": initial_category} if initial_category in valid_categories else None
        support_form = WebsiteEnquiryForm(initial=initial or {})
    offers, catalogue_state, catalogue_checked_at = _load_public_catalogue()
    selected_id = request.GET.get("offer") or (support_form.data.get("offer") if support_form.is_bound else "")
    selected = selected_offer_summary(selected_id, request.GET.get("v")) if selected_id else None
    if selected and not support_form.is_bound:
        support_form.initial.update({
            "offer": selected["id"], "offer_version": selected["version"],
            "category": WebsiteEnquiryForm.CATEGORY_APPLICATION,
            "subject": f"Phone enquiry: {selected['name']}",
        })
    return {
        "section": section,
        "support_form": support_form,
        "support_email": settings.TENGA_SUPPORT_EMAIL,
        "support_success": request.GET.get("support") == "sent",
        "public_phone_offers": offers,
        "catalogue_state": catalogue_state,
        "catalogue_checked_at": catalogue_checked_at,
        "public_brands": _public_brands(offers),
        "hero_offer": _hero_offer(offers),
        "selected_offer": selected,
        "selected_offer_id": selected["id"] if selected else "",
        "markets": MARKETS,
        "map_source": MAP_SOURCE,
        "map_sources": MAP_SOURCES,
        "why_facts": [dict(f, url=WHY_SOURCES[f["source"]][1]) for f in WHY_FACTS],
        "why_sources": WHY_SOURCES,
    }


def _render_landing(request, *, section="", support_form=None):
    return render(
        request,
        "website/landing.html",
        _landing_context(request, section=section, support_form=support_form),
    )


def landing(request):
    return _render_landing(request)


def about(request):
    return _render_landing(request, section="why")


def how_it_works(request):
    return _render_landing(request, section="process")


def merchants(request):
    return _render_landing(request, section="support")


def customers(request):
    return _render_landing(request, section="company")


def faq(request):
    return _render_landing(request, section="faq")


def _support_rate_limited(request):
    remote_address = request.META.get("REMOTE_ADDR", "unknown")
    digest = hashlib.sha256(remote_address.encode("utf-8", errors="ignore")).hexdigest()[:24]
    key = f"website-support:{digest}"
    if cache.add(key, 1, timeout=settings.TENGA_SUPPORT_RATE_WINDOW):
        return False
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=settings.TENGA_SUPPORT_RATE_WINDOW)
        count = 1
    return count > settings.TENGA_SUPPORT_RATE_LIMIT


def _offer_lines(form):
    """The selected phone, revalidated against the live catalogue at send time."""
    offer_id = form.cleaned_data.get("offer")
    if not offer_id:
        return []
    current = selected_offer_summary(offer_id, form.cleaned_data.get("offer_version"))
    if current is None:
        return ["", f"Selected phone: offer #{offer_id} (no longer on sale)"]
    lines = ["", f"Selected phone: {current['name']} (offer #{current['id']}, price version {current['version']})",
             f"Current terms: {current['summary']}"]
    if current["changed"]:
        lines.append("Note: the price changed after the customer viewed it. Confirm the current terms with them.")
    return lines


def _enquiry_recipient(category):
    """Solar quote requests go to the solar team's inbox when one is configured
    (TENGA_SOLAR_ENQUIRY_EMAIL); everything else, and solar without it, to support."""
    if category == WebsiteEnquiryForm.CATEGORY_SOLAR:
        return getattr(settings, "TENGA_SOLAR_ENQUIRY_EMAIL", "") or settings.TENGA_SUPPORT_EMAIL
    return settings.TENGA_SUPPORT_EMAIL


def _send_support_enquiry(request, form):
    category_label = form.category_label
    subject = (
        f"[Tenga Website][{category_label}] {form.cleaned_data['subject']}"
        f" — {form.cleaned_data['full_name']}"
    )
    originating_page = request.POST.get("originating_page", "").strip()[:500]
    if not originating_page:
        originating_page = request.META.get("HTTP_REFERER", "")[:500] or request.build_absolute_uri("/")
    body = "\n".join(
        [
            "Tenga public website enquiry",
            "",
            f"Full name: {form.cleaned_data['full_name']}",
            f"Email: {form.cleaned_data['email']}",
            f"Phone: {form.cleaned_data.get('phone') or 'Not provided'}",
            f"Category: {category_label}",
            f"Subject: {form.cleaned_data['subject']}",
            f"Consent: {'Yes' if form.cleaned_data['consent'] else 'No'}",
            f"Submitted at: {timezone.now().isoformat()}",
            f"Originating page: {originating_page}",
            *_offer_lines(form),
            "",
            "Message:",
            form.cleaned_data["message"],
        ]
    )
    email = EmailMessage(
        subject=subject,
        body=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[_enquiry_recipient(form.cleaned_data.get("category"))],
        reply_to=[form.cleaned_data["email"]],
    )
    return email.send(fail_silently=False)


def _notify_support_record(*, category, subject, body, reply_to=""):
    """Deliver non-contact public forms through the same private support mailbox."""
    if not settings.TENGA_SUPPORT_EMAIL_DELIVERY_ENABLED:
        return 0
    email = EmailMessage(
        subject=f"[Tenga Website][{category}] {subject}",
        body=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[settings.TENGA_SUPPORT_EMAIL],
        reply_to=[reply_to] if reply_to else None,
    )
    try:
        return email.send(fail_silently=False)
    except Exception:
        logger.exception("Public website record notification failed")
        return 0


def contact(request):
    if request.method != "POST":
        return _render_landing(request, section="support")

    form = WebsiteEnquiryForm(request.POST)
    if form.is_valid():
        if form.cleaned_data.get("website"):
            form.add_error(None, "We could not submit that enquiry. Please email support directly.")
        elif _support_rate_limited(request):
            form.add_error(
                None,
                "Too many enquiries were submitted from this connection. Please wait a few minutes or email support directly.",
            )
        elif not settings.TENGA_SUPPORT_EMAIL_DELIVERY_ENABLED:
            form.add_error(
                None,
                "We could not send your enquiry right now. Please email support@tenga.africa.",
            )
        else:
            try:
                delivered = _send_support_enquiry(request, form)
            except Exception:
                logger.exception("Public website support email delivery failed")
                delivered = 0
            if delivered == 1:
                return redirect(f"{reverse('public_home')}?support=sent#support")
            form.add_error(
                None,
                "We could not send your enquiry right now. Please email support@tenga.africa.",
            )

    return _render_landing(request, section="support", support_form=form)


def terms(request):
    return render(request, "website/terms.html", {})


def privacy(request):
    return render(request, "website/privacy.html", {})


def payment_terms(request):
    return render(request, "website/payment_terms.html", {})


def merchant_terms(request):
    return render(request, "website/merchant_terms.html", {})


def merchant_signup(request):
    from .models import MerchantLead

    if request.method == "POST":
        data = request.POST
        errors = []

        business_name = data.get("business_name", "").strip()
        owner_full_name = data.get("owner_full_name", "").strip()
        phone = data.get("phone", "").strip()
        district = data.get("district", "").strip()
        if district == "Mzuzu":
            district = "Mzuzu City"
        business_type = data.get("business_type", "").strip()

        if not business_name:
            errors.append("Business name is required.")
        if not owner_full_name:
            errors.append("Owner full name is required.")
        if not phone:
            errors.append("Phone number is required.")
        if not district:
            errors.append("District is required.")
        elif district not in MALAWI_DISTRICTS:
            errors.append("Choose a district or city from the list.")
        if not business_type:
            errors.append("Business type is required.")

        if not errors:
            reg_raw = data.get("has_business_registration", "")
            has_reg = True if reg_raw == "yes" else (False if reg_raw == "no" else None)

            try:
                monthly_sales = int(data.get("estimated_monthly_phone_sales") or 0)
            except (ValueError, TypeError):
                monthly_sales = 0

            lead = MerchantLead.objects.create(
                business_name=business_name,
                owner_full_name=owner_full_name,
                phone=phone,
                whatsapp_phone=data.get("whatsapp_phone", "").strip(),
                email=data.get("email", "").strip(),
                district=district,
                area=data.get("area", "").strip(),
                business_type=business_type,
                estimated_monthly_phone_sales=monthly_sales,
                has_business_registration=has_reg,
                preferred_payout_method=data.get("preferred_payout_method", "").strip(),
                message=data.get("message", "").strip(),
                source="public_site",
            )
            _notify_support_record(
                category="Merchant partnership",
                subject=f"Merchant enquiry — {lead.business_name}",
                reply_to=lead.email,
                body=f"Merchant: {lead.business_name}\nContact: {lead.owner_full_name}\nPhone: {lead.phone}\nDistrict: {lead.district}\n\n{lead.message}",
            )
            return redirect("website_merchant_signup_success")

        return render(request, "website/merchant_signup.html", {
            "errors": errors,
            "post": data,
            "districts": MALAWI_DISTRICTS,
        })

    return render(request, "website/merchant_signup.html", {"districts": MALAWI_DISTRICTS})


def merchant_signup_success(request):
    return render(request, "website/merchant_signup_success.html", {})


def careers(request):
    from .models import CareerLead

    if request.method == "POST":
        data = request.POST
        files = request.FILES
        errors = []

        full_name = data.get("full_name", "").strip()
        phone = data.get("phone", "").strip()
        district = data.get("district", "").strip()
        if district == "Mzuzu":
            district = "Mzuzu City"
        role_interested = data.get("role_interested", "").strip()

        if not full_name:
            errors.append("Full name is required.")
        if not phone:
            errors.append("Phone number is required.")
        if not district:
            errors.append("District is required.")
        elif district not in MALAWI_DISTRICTS:
            errors.append("Choose a district or city from the list.")
        if not role_interested:
            errors.append("Please select a role you are interested in.")

        cv = files.get("cv_file")
        if cv:
            ext = os.path.splitext(cv.name)[1].lower()
            if ext not in (".pdf", ".doc", ".docx"):
                errors.append("CV must be a PDF or Word document (.pdf, .doc, .docx).")
            elif cv.size > 5 * 1024 * 1024:
                errors.append("CV file must be under 5 MB.")

        if not errors:
            lead = CareerLead(
                full_name=full_name,
                phone=phone,
                email=data.get("email", "").strip(),
                district=district,
                role_interested=role_interested,
                note=data.get("note", "").strip(),
            )
            if cv:
                lead.cv_file = cv
            lead.save()
            _notify_support_record(
                category="Careers",
                subject=f"Career enquiry — {lead.full_name}",
                reply_to=lead.email,
                body=f"Candidate: {lead.full_name}\nPhone: {lead.phone}\nDistrict: {lead.district}\nArea of interest: {lead.role_interested}\n\n{lead.note}",
            )
            return redirect("website_careers_success")

        return render(request, "website/careers.html", {
            "errors": errors,
            "post": data,
            "districts": MALAWI_DISTRICTS,
        })

    return render(request, "website/careers.html", {"districts": MALAWI_DISTRICTS})


def careers_success(request):
    return render(request, "website/careers_success.html", {})
