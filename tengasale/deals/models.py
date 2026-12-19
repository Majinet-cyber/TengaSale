from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models



def deposit_policy_bounds():
    """The one deposit policy (TENGA_DEPOSIT_PERCENT_MIN/MAX), shared with the HQ
    pricing service. A deliberate 0% is valid wherever the policy allows it."""
    from django.conf import settings

    return (
        Decimal(str(getattr(settings, "TENGA_DEPOSIT_PERCENT_MIN", "13"))),
        Decimal(str(getattr(settings, "TENGA_DEPOSIT_PERCENT_MAX", "16"))),
    )


def validate_deposit_policy(value):
    from django.core.exceptions import ValidationError

    low, high = deposit_policy_bounds()
    if value is not None and not low <= value <= high:
        raise ValidationError(f"Deposit policy allows {low:g}% to {high:g}%.")

class DeviceBrand(models.Model):
    name = models.CharField(max_length=100, unique=True)
    logo = models.ImageField(upload_to="brand_logos/", blank=True, null=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class DeviceDeal(models.Model):
    CONDITION_NEW = "new"
    CONDITION_USED = "used"
    CONDITION_REFURBISHED = "refurbished"
    CONDITION_CHOICES = [
        (CONDITION_NEW, "New"),
        (CONDITION_USED, "Used"),
        (CONDITION_REFURBISHED, "Refurbished"),
    ]

    STOCK_IN = "in_stock"
    STOCK_LIMITED = "limited"
    STOCK_OUT = "out_of_stock"
    STOCK_CHOICES = [
        (STOCK_IN, "In Stock"),
        (STOCK_LIMITED, "Limited Stock"),
        (STOCK_OUT, "Out of Stock"),
    ]

    LOCK_NONE = ""
    LOCK_KNOX = "knox"
    LOCK_NUOVO = "nuovo"
    LOCK_UPYA = "upya"
    LOCK_PREDIKT = "predikt"
    LOCK_PARETIX = "paretix"
    LOCK_TRANSUNION = "transunion"
    LOCK_MOCK = "mock"
    LOCK_OTHER = "other"
    LOCK_CHOICES = [
        ("", "None / Not Configured"),
        ("paytrigger", "PayTrigger"),
        ("mock", "Mock / Sandbox"),
        ("knox", "Knox (Samsung)"),
        ("nuovo", "NuovoPay"),
        ("upya", "Upya"),
        ("predikt", "Predikt"),
        ("paretix", "Paretix"),
        ("transunion", "TransUnion"),
        ("other", "Other"),
    ]

    brand = models.ForeignKey(DeviceBrand, on_delete=models.CASCADE, related_name="deals")
    model_name = models.CharField(max_length=120)
    specs = models.CharField(max_length=80)
    condition = models.CharField(max_length=20, choices=CONDITION_CHOICES, default=CONDITION_NEW)
    country = models.CharField(max_length=10, default="MW")

    cash_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    min_cash_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    max_cash_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    default_cash_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    deposit_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=13,
        validators=[validate_deposit_policy],
    )
    loan_multiplier = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("2.5"))
    term_months = models.PositiveIntegerField(default=12)
    # Plan lengths HQ offers at sale, each with its discount off the 12-month
    # reference total (cash price x multiplier), e.g. {"3": "25", "6": "15", "12": "0"}.
    # Empty = legacy offer: only `term_months` is offered, at the reference total.
    term_discounts = models.JSONField(default=dict, blank=True)
    unlock_days = models.PositiveIntegerField(
        default=7,
        help_text="Number of days of device access granted by the deposit payment.",
    )

    total_12_month_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)
    # Replaced by upya_sync.UpyaOfferDeal (one checked deal per phone, plan and price). Kept for its history only.
    upya_deal_number = models.CharField(max_length=60, blank=True, default="")
    upya_product_reference = models.CharField(
        max_length=80, blank=True, default="", help_text="The same phone in Upya (productReference). Chosen by HQ, never guessed.")
    is_featured = models.BooleanField(default=False)
    popularity_score = models.PositiveIntegerField(default=0)

    # Commission rates
    merchant_commission_rate = models.DecimalField(
        max_digits=6, decimal_places=4, default=Decimal("0.0100"),
        help_text="Merchant commission rate (e.g. 0.01 = 1%)",
    )
    underwriter_commission_rate = models.DecimalField(
        max_digits=6, decimal_places=4, default=Decimal("0.0700"),
        help_text="Underwriter commission rate (e.g. 0.07 = 7%)",
    )
    arrears_penalty_rate = models.DecimalField(
        max_digits=6, decimal_places=4, default=Decimal("0.1400"),
        help_text="Arrears/penalty deduction rate (e.g. 0.14 = 14%)",
    )

    # Publication / pricing workspace -------------------------------------------------
    # A draft is invisible to merchants, underwriters and the public catalogue. Only
    # HQ publishes an offer, and only once it has a price and a verified photo.
    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_RETIRED = "retired"
    PUBLICATION_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_PUBLISHED, "Published"),
        (STATUS_RETIRED, "Retired"),
    ]
    FREQ_DAILY = "daily"
    FREQ_WEEKLY = "weekly"
    FREQ_MONTHLY = "monthly"
    FREQUENCY_CHOICES = [
        (FREQ_DAILY, "Daily"),
        (FREQ_WEEKLY, "Weekly"),
        (FREQ_MONTHLY, "Monthly"),
    ]
    publication_status = models.CharField(
        max_length=12, choices=PUBLICATION_CHOICES, default=STATUS_DRAFT, db_index=True,
    )
    procurement_cost = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="What Tenga pays for one handset. Internal; never shown to merchants or customers.",
    )
    installment_frequency = models.CharField(
        max_length=10, choices=FREQUENCY_CHOICES, default=FREQ_DAILY,
        help_text="Billing schedule for instalments after the deposit.",
    )
    photo_key = models.CharField(
        max_length=80, blank=True, default="",
        help_text="Key of a verified photo in deals/device_media.py. Empty = no verified photo.",
    )
    pricing_version = models.PositiveIntegerField(
        default=1, help_text="Increments on every HQ price change; used for quote snapshots and edit conflicts.",
    )
    published_at = models.DateTimeField(null=True, blank=True)
    price_effective_at = models.DateTimeField(null=True, blank=True)
    # HQ edits saved as a draft on a live offer. Never used for quotes until published.
    pending_changes = models.JSONField(default=dict, blank=True)
    pending_base_version = models.PositiveIntegerField(null=True, blank=True)
    pending_saved_at = models.DateTimeField(null=True, blank=True)
    pending_saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )

    # Operations
    stock_status = models.CharField(max_length=20, choices=STOCK_CHOICES, default=STOCK_IN)
    is_lock_ready = models.BooleanField(default=True)
    lock_provider = models.CharField(max_length=20, blank=True, default="")
    catalog_source = models.CharField(max_length=60, blank=True, default="", db_index=True)
    notes = models.TextField(blank=True)

    # Audit
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="deals_created",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="deals_updated",
    )
    created_at = models.DateTimeField(auto_now_add=True, null=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)

    def calculated_total_loan(self, cash_price=None):
        selected_price = Decimal(cash_price) if cash_price is not None else self.default_cash_price
        return round(selected_price * self.loan_multiplier, 2)

    def calculated_deposit(self, cash_price=None):
        total_loan = self.calculated_total_loan(cash_price)
        return round((total_loan * self.deposit_percent) / Decimal("100"), 2)

    def calculated_monthly_payment(self, cash_price=None, term_months=None):
        total_loan = self.calculated_total_loan(cash_price)
        term = int(term_months or self.term_months or 12)
        if term <= 0:
            term = 12
        return round(total_loan / Decimal(term), 2)

    def calculated_daily_payment(self, cash_price=None, term_months=None):
        total_loan = self.calculated_total_loan(cash_price)
        term = int(term_months or self.term_months or 12)
        if term <= 0:
            term = 12
        return round(total_loan / Decimal(term * 30), 2)

    def calculated_6_month_total(self, cash_price=None):
        return round(self.calculated_total_loan(cash_price) * Decimal("0.85"), 2)

    def calculated_6_month_monthly(self, cash_price=None):
        return round(self.calculated_6_month_total(cash_price) / Decimal("6"), 2)

    def calculated_6_month_daily(self, cash_price=None):
        return round(self.calculated_6_month_total(cash_price) / Decimal("180"), 2)

    def calculated_3_month_total(self, cash_price=None):
        return round(self.calculated_total_loan(cash_price) * Decimal("0.75"), 2)

    def calculated_3_month_monthly(self, cash_price=None):
        return round(self.calculated_3_month_total(cash_price) / Decimal("3"), 2)

    def calculated_3_month_daily(self, cash_price=None):
        return round(self.calculated_3_month_total(cash_price) / Decimal("90"), 2)

    @property
    def deposit_amount(self):
        return self.calculated_deposit(self.default_cash_price or self.cash_price)

    @property
    def monthly_payment(self):
        return self.calculated_monthly_payment(self.default_cash_price or self.cash_price)

    @property
    def daily_payment(self):
        return self.calculated_daily_payment(self.default_cash_price or self.cash_price)

    @property
    def weekly_payment(self):
        return round(self.daily_payment * 7, 2)

    @property
    def two_week_payment(self):
        return round(self.daily_payment * 14, 2)

    @property
    def two_month_payment(self):
        return round(self.monthly_payment * 2, 2)

    @property
    def early_3_month_price(self):
        return self.calculated_3_month_total(self.default_cash_price or self.cash_price)

    @property
    def early_6_month_price(self):
        return self.calculated_6_month_total(self.default_cash_price or self.cash_price)

    def clean(self):
        super().clean()
        errors = {}

        if self.deposit_percent is not None:
            low, high = deposit_policy_bounds()
            if self.deposit_percent < low:
                errors["deposit_percent"] = f"Deposit percent cannot be below {low:g}%."
            elif self.deposit_percent > high:
                errors["deposit_percent"] = f"Deposit percent cannot be above {high:g}%."

        if (
            self.min_cash_price is not None
            and self.default_cash_price is not None
            and self.max_cash_price is not None
            and self.min_cash_price > 0
            and self.max_cash_price > 0
            and not self.min_cash_price <= self.default_cash_price <= self.max_cash_price
        ):
            errors["default_cash_price"] = "Default cash price must be between min and max cash price."

        if errors:
            raise ValidationError(errors)

    # ---- catalogue identity / availability -------------------------------------------
    @property
    def selling_price(self) -> Decimal:
        """The one published cash selling price (core.commercial resolution order)."""
        from core.commercial import _deal_cash_price
        return _deal_cash_price(self)

    @property
    def has_price_range(self) -> bool:
        return bool(self.min_cash_price and self.max_cash_price and self.max_cash_price > 0)

    def allowed_cash_price(self, requested=None) -> Decimal:
        """Server-side price control: merchants never set their own price.

        Without an HQ range the published selling price is fixed; with a range the
        requested value must lie inside it. Raises ValueError otherwise."""
        price = self.selling_price
        if requested in (None, ""):
            return price
        try:
            requested = Decimal(str(requested)).quantize(Decimal("0.01"))
        except Exception:
            raise ValueError("Enter a valid cash price.")
        if self.has_price_range:
            if not self.min_cash_price <= requested <= self.max_cash_price:
                raise ValueError("Cash price must stay within the selected deal price range.")
            return requested
        if requested != price:
            raise ValueError("This phone has a fixed HQ price. Prices can only be changed by HQ.")
        return price

    @property
    def is_published(self) -> bool:
        return self.publication_status == self.STATUS_PUBLISHED and self.is_active

    @property
    def display_brand(self) -> str:
        from .brand_utils import brand_display_name
        return brand_display_name(self.brand.name)

    @property
    def display_name(self) -> str:
        brand = self.display_brand
        name = self.model_name.strip()
        return name if name.lower().startswith(brand.lower()) else f"{brand} {name}"

    @property
    def spec_label(self) -> str:
        from .brand_utils import spec_label
        return spec_label(self.specs)

    @property
    def photo(self):
        from .device_media import photo_for_deal
        return photo_for_deal(self)

    @property
    def has_conflicting_prices(self) -> bool:
        cash, default = Decimal(self.cash_price or 0), Decimal(self.default_cash_price or 0)
        return cash > 0 and default > 0 and cash != default

    def offered_terms(self, term_discounts=None) -> list[int]:
        """Plan lengths a merchant may sell, shortest first."""
        from .quote import parse_term_discounts

        discounts = parse_term_discounts(self.term_discounts if term_discounts is None else term_discounts)
        return sorted(discounts) if discounts else [int(self.term_months or 12)]

    def term_discount_for(self, term_months, term_discounts=None):
        from .quote import parse_term_discounts

        discounts = parse_term_discounts(self.term_discounts if term_discounts is None else term_discounts)
        return discounts.get(int(term_months), Decimal("0"))

    def publication_blockers(self) -> list[str]:
        """Reasons this offer may not be published. Empty list = publishable."""
        blockers = []
        if self.selling_price <= 0:
            blockers.append("Set a cash selling price.")
        if self.has_conflicting_prices:
            blockers.append("Two different cash prices are stored. Save the correct price first.")
        if not self.photo:
            blockers.append("Add a verified photo of this exact model.")
        from .brand_utils import brand_logo_path
        if not brand_logo_path(self.brand.name):
            blockers.append("Brand has no verified logo.")
        if not self.model_name.strip():
            blockers.append("Model name is missing.")
        from .quote import term_plan_problems
        blockers.extend(term_plan_problems(self.selling_price, self.loan_multiplier, self.term_discounts))
        return blockers

    def pricing_warnings(self) -> list[str]:
        """Data-quality signals HQ should check; never auto-corrected."""
        warnings = []
        cash, default = Decimal(self.cash_price or 0), Decimal(self.default_cash_price or 0)
        if cash > 0 and default > 0 and cash != default:
            ratio = max(cash, default) / min(cash, default)
            note = " (about 10× apart; possible typing error)" if Decimal("9") <= ratio <= Decimal("11") else ""
            warnings.append(
                f"Two different prices are stored: MWK {cash:,.0f} and MWK {default:,.0f}{note}. "
                f"Quotes use MWK {self.selling_price:,.0f}. Save the correct price to fix this."
            )
        if self.procurement_cost and self.selling_price and self.procurement_cost >= self.selling_price:
            warnings.append("Cash price is not above the handset cost.")
        from .quote import term_plan_problems
        if not self.term_discounts:
            if int(self.term_months or 12) < 12:
                warnings.append(f"Legacy plan: only a {self.term_months}-month plan is offered, at the full 12-month total. Set plan prices to review it.")
            else:
                warnings.append("Only the 12-month plan is offered. Set prices for 3- and 6-month plans to offer them.")
        else:
            warnings.extend(term_plan_problems(self.selling_price, self.loan_multiplier, self.term_discounts))
        from .brand_utils import canonical_brand
        if canonical_brand(self.brand.name) != self.brand.name.strip():
            warnings.append(f"Brand is stored as “{self.brand.name}”; it should be {canonical_brand(self.brand.name)}.")
        return warnings

    def __str__(self):
        return f"{self.brand.name} {self.model_name} {self.specs}"


class DealPriceChange(models.Model):
    """Immutable record of every HQ pricing/publication change to an offer."""

    deal = models.ForeignKey(DeviceDeal, on_delete=models.PROTECT, related_name="price_changes")
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="deal_price_changes",
    )
    changed_at = models.DateTimeField(auto_now_add=True, db_index=True)
    effective_at = models.DateTimeField()
    from_version = models.PositiveIntegerField()
    to_version = models.PositiveIntegerField()
    previous = models.JSONField(default=dict)
    new = models.JSONField(default=dict)
    publication_status = models.CharField(max_length=12)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-changed_at"]

    def changed_fields(self):
        return [key for key in sorted(set(self.previous) | set(self.new)) if self.previous.get(key) != self.new.get(key)]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValueError("Price history is immutable.")
        return super().save(*args, **kwargs)
