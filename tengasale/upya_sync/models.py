"""
Local mirror of the Upya portfolio.

These tables are a CACHE of Upya, which is the source of truth for financed
customers, contracts, payments, schedules and balances. Nothing in Tenga may
edit these figures except the sync service writing what Upya returned.
Every money field is copied verbatim from the Upya field named in its
help_text; nothing here is calculated by Tenga.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class UpyaContract(models.Model):
    contract_number = models.CharField(max_length=60, unique=True, help_text="Upya contractNumber")
    upya_id = models.CharField(max_length=40, blank=True, db_index=True, help_text="Upya _id")
    contract_type = models.CharField(max_length=20, blank=True, help_text="Upya type (PAYG, INSTALMENTS, …)")
    status = models.CharField(max_length=20, blank=True, db_index=True, help_text="Upya status")
    onboarding_status = models.CharField(max_length=20, blank=True, db_index=True,
                                         help_text="Upya onboardingStatus. An unsigned contract still has status LOCKED")
    client_number = models.CharField(max_length=60, blank=True, db_index=True)
    client_name = models.CharField(max_length=180, blank=True)
    client_mobile = models.CharField(max_length=40, blank=True, db_index=True)
    payg_number = models.CharField(max_length=60, blank=True, db_index=True)
    serial_number = models.CharField(max_length=60, blank=True, db_index=True, help_text="Upya asset.serialNumber (IMEI for phones)")
    product_name = models.CharField(max_length=160, blank=True)
    product_reference = models.CharField(max_length=80, blank=True)
    manufacturer = models.CharField(max_length=120, blank=True)
    deal_name = models.CharField(max_length=160, blank=True)
    agent_number = models.CharField(max_length=60, blank=True)
    agent_name = models.CharField(max_length=160, blank=True)
    currency = models.CharField(max_length=5, blank=True, help_text="Upya ccy")

    total_cost = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Upya totalCost")
    total_paid = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Upya totalPaid")
    remaining_debt = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Upya remainingDebt")
    unused_balance = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Upya unUsedBalance (saved balance)")
    upfront_payment = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Upya pricingSchedule.upfrontPayment")
    upfront_days = models.IntegerField(null=True, blank=True, help_text="Upya pricingSchedule.upfrontDays")
    recurrent_payment = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Upya pricingSchedule.recurrentPayment")
    min_payment = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Upya pricingSchedule.minPayment")
    frequency_days = models.IntegerField(null=True, blank=True, help_text="Upya pricingSchedule.freq")
    cost_of_goods = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Upya loanSchedule.costOfGoods")
    duration = models.IntegerField(null=True, blank=True, help_text="Upya loanSchedule.duration")
    periods_paid = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Upya periodsPaid")
    periods_left = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Upya periodsLeft")

    signing_date = models.DateTimeField(null=True, blank=True)
    next_status_update = models.DateTimeField(null=True, blank=True, help_text="Upya nextStatusUpdate (when access ends without payment)")
    next_due_date = models.DateTimeField(null=True, blank=True)
    last_status_update = models.DateTimeField(null=True, blank=True)
    paid_off_date = models.DateTimeField(null=True, blank=True)
    write_off_date = models.DateTimeField(null=True, blank=True)
    repossession_date = models.DateTimeField(null=True, blank=True)

    upya_updated_at = models.DateTimeField(null=True, blank=True, db_index=True)
    raw = models.JSONField(default=dict, blank=True)
    synced_at = models.DateTimeField(default=timezone.now)

    # Tenga-owned. Upya holds test contracts too and nothing in its data marks them, so HQ decides. The sync never writes these.
    REVIEW_REAL, REVIEW_TEST = "real", "test"
    review = models.CharField(max_length=6, blank=True, default="", db_index=True,
                              choices=[("", "Not reviewed"), (REVIEW_REAL, "Real"), (REVIEW_TEST, "Test")])
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    missing_since = models.DateTimeField(null=True, blank=True, help_text="Set when a full copy no longer finds it in Upya")

    class Meta:
        ordering = ["-signing_date", "contract_number"]
        indexes = [models.Index(fields=["status", "next_status_update"])]

    def __str__(self):
        return f"{self.contract_number} ({self.status})"

    @property
    def progress_percent(self) -> int:
        if not self.total_cost or self.total_cost <= 0 or self.total_paid is None:
            return 0
        return max(0, min(100, int(self.total_paid * 100 / self.total_cost)))

    @property
    def is_open(self) -> bool:
        return self.status in ("ENABLED", "LOCKED")


class UpyaPayment(models.Model):
    fingerprint = models.CharField(max_length=64, unique=True, help_text="Upya _id, or a hash of contract/transaction/date/amount")
    contract_number = models.CharField(max_length=60, db_index=True)
    contract = models.ForeignKey(UpyaContract, on_delete=models.SET_NULL, null=True, blank=True, related_name="payments")
    paid_at = models.DateTimeField(null=True, blank=True, db_index=True, help_text="Upya date")
    amount = models.DecimalField(max_digits=14, decimal_places=2, help_text="Upya amount")
    currency = models.CharField(max_length=5, blank=True)
    status = models.CharField(max_length=20, blank=True, db_index=True, help_text="Upya status (ACCEPTED, REVERSED, …)")
    payment_type = models.CharField(max_length=60, blank=True)
    operator = models.CharField(max_length=60, blank=True)
    source = models.CharField(max_length=60, blank=True)
    transaction_id = models.CharField(max_length=120, blank=True, db_index=True)
    payment_reference = models.CharField(max_length=120, blank=True)
    days = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True, help_text="Upya days of access bought")
    is_down_payment = models.BooleanField(default=False)
    raw = models.JSONField(default=dict, blank=True)
    synced_at = models.DateTimeField(default=timezone.now)
    missing_since = models.DateTimeField(null=True, blank=True, help_text="Set when a full copy no longer finds it in Upya")

    CONFIRMED_STATUSES = ("ACCEPTED", "ASSIGNED")

    class Meta:
        ordering = ["-paid_at"]
        indexes = [models.Index(fields=["status", "paid_at"])]

    def __str__(self):
        return f"{self.contract_number} {self.amount} {self.status}"

    @property
    def is_confirmed(self) -> bool:
        return self.status in self.CONFIRMED_STATUSES


class UpyaAsset(models.Model):
    serial_number = models.CharField(max_length=60, unique=True, help_text="Upya serialNumber (IMEI 1 for phones)")
    imei2 = models.CharField(max_length=60, blank=True, db_index=True)
    payg_number = models.CharField(max_length=60, blank=True, db_index=True)
    status = models.CharField(max_length=20, blank=True, db_index=True, help_text="Upya status (INSTOCK, DEPLOYED, …)")
    product_name = models.CharField(max_length=160, blank=True)
    manufacturer = models.CharField(max_length=120, blank=True)
    contract_number = models.CharField(max_length=60, blank=True, db_index=True)
    purchase_price = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Upya purchasePrice")
    book_value = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Upya bookValue")
    lockable = models.BooleanField(null=True)
    license_provider = models.CharField(max_length=60, blank=True)
    managed_by = models.CharField(max_length=60, blank=True)
    next_locking_date = models.DateTimeField(null=True, blank=True)
    upya_updated_at = models.DateTimeField(null=True, blank=True, db_index=True)
    raw = models.JSONField(default=dict, blank=True)
    synced_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["serial_number"]

    def __str__(self):
        return f"{self.serial_number} ({self.status})"


class UpyaSyncRun(models.Model):
    MODE_FULL = "full"
    MODE_INCREMENTAL = "incremental"
    MODE_CONTRACT = "contract"
    MODE_CHOICES = [(MODE_FULL, "Full import"), (MODE_INCREMENTAL, "Incremental"), (MODE_CONTRACT, "Single contract")]

    STATUS_RUNNING = "running"
    STATUS_SUCCESS = "success"
    STATUS_PARTIAL = "partial"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [(STATUS_RUNNING, "Running"), (STATUS_SUCCESS, "Succeeded"), (STATUS_PARTIAL, "Partly failed"), (STATUS_FAILED, "Failed")]

    mode = models.CharField(max_length=20, choices=MODE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_RUNNING, db_index=True)
    trigger = models.CharField(max_length=40, blank=True, help_text="schedule, manual, webhook, command")
    triggered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    since = models.DateTimeField(null=True, blank=True, help_text="Incremental window start")
    counts = models.JSONField(default=dict, blank=True, help_text="{collection: {fetched, created, updated}}")
    errors = models.JSONField(default=list, blank=True, help_text="Operator-safe error messages (no secrets)")
    requests_made = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.get_mode_display()} {self.started_at:%Y-%m-%d %H:%M} {self.status}"

    @property
    def duration_seconds(self):
        if not self.finished_at:
            return None
        return int((self.finished_at - self.started_at).total_seconds())


class UpyaWebhookDelivery(models.Model):
    delivery_id = models.CharField(max_length=80, unique=True, help_text="X-Webhook-Delivery-Id / deliveryId")
    event_type = models.CharField(max_length=40, blank=True)
    action = models.CharField(max_length=40, blank=True)
    contract_number = models.CharField(max_length=60, blank=True, db_index=True)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(max_length=40, blank=True)
    error = models.CharField(max_length=255, blank=True)
    payload = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-received_at"]


class UpyaOutboxItem(models.Model):
    """Durable outbound Upya work, written in the same transaction as the
    business change that needs it. Sent later by ``upya_sync.outbox``.

    ``operation_key`` is stable and unique, so enqueueing twice is harmless
    and a retry can never become a second remote create.
    """

    OP_CREATE_CLIENT = "create_client"
    OP_CREATE_CONTRACT = "create_contract"
    OP_CHOICES = [(OP_CREATE_CLIENT, "Create client"), (OP_CREATE_CONTRACT, "Create contract")]

    ST_PENDING = "pending"
    ST_IN_FLIGHT = "in_flight"
    ST_SUCCEEDED = "succeeded"
    ST_RECONCILE = "needs_reconcile"   # outcome unknown, no safe lookup: HQ decides
    ST_HELD = "held"                   # writes disabled or prerequisite missing
    ST_FAILED = "failed"               # permanent, safe error recorded
    STATUS_CHOICES = [
        (ST_PENDING, "Pending"), (ST_IN_FLIGHT, "In flight"), (ST_SUCCEEDED, "Succeeded"),
        (ST_RECONCILE, "Needs reconciliation"), (ST_HELD, "Held"), (ST_FAILED, "Failed"),
    ]

    operation = models.CharField(max_length=30, choices=OP_CHOICES)
    operation_key = models.CharField(max_length=120, unique=True)
    application = models.ForeignKey(
        "applications.FinancingApplication", on_delete=models.PROTECT, related_name="upya_outbox_items",
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=ST_PENDING, db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now, db_index=True)
    remote_ref = models.CharField(max_length=80, blank=True)
    last_error = models.CharField(max_length=200, blank=True, help_text="Safe, redacted summary only")
    last_request_id = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.operation} {self.operation_key} [{self.status}]"


class UpyaRecord(models.Model):
    """Copy of the smaller Upya lists: customers, products and agents. Only what Tenga needs to match records."""

    kind = models.CharField(max_length=20, db_index=True)
    number = models.CharField(max_length=80, help_text="Upya's own number or reference")
    name = models.CharField(max_length=180, blank=True)
    status = models.CharField(max_length=30, blank=True)
    external_id = models.CharField(max_length=80, blank=True, db_index=True, help_text="Upya externalId")
    details = models.JSONField(default=dict, blank=True)
    synced_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["kind", "name"]
        constraints = [models.UniqueConstraint(fields=["kind", "number"], name="upya_record_once")]


class UpyaSchedule(models.Model):
    """One due date of one contract, exactly as Upya calculated it."""

    upya_id = models.CharField(max_length=40, unique=True)
    contract_number = models.CharField(max_length=60, blank=True, db_index=True)
    rank = models.IntegerField(null=True, blank=True)
    due_at = models.DateTimeField(null=True, blank=True, db_index=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    paid_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    missing_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    paid = models.BooleanField(null=True)
    paid_on = models.DateTimeField(null=True, blank=True)
    late = models.BooleanField(null=True)
    cancelled = models.BooleanField(default=False)
    synced_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["contract_number", "rank"]


class PortfolioSnapshot(models.Model):
    """The portfolio at the close of one Malawi day. History starts when this started; it is never filled in backwards."""

    day = models.DateField()
    version = models.PositiveSmallIntegerField(help_text="reporting.METRICS_VERSION the values were made with")
    taken_at = models.DateTimeField()
    values = models.JSONField(default=dict)
    coverage = models.JSONField(default=dict)

    class Meta:
        ordering = ["-day"]
        constraints = [models.UniqueConstraint(fields=["day", "version"], name="portfolio_snapshot_once_a_day")]


class UpyaDeal(models.Model):
    """Copy of an Upya deal (its pricing terms). Read-only: deals are made and priced in Upya."""

    deal_number = models.CharField(max_length=60, unique=True)
    name = models.CharField(max_length=160, blank=True)
    version = models.IntegerField(null=True, blank=True)
    deal_type = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=20, blank=True)
    currency = models.CharField(max_length=5, blank=True)
    total_cost = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    upfront = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    recurring = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    every_days = models.IntegerField(null=True, blank=True)
    product_name = models.CharField(max_length=160, blank=True)
    product_reference = models.CharField(max_length=80, blank=True)
    no_approval_needed = models.BooleanField(null=True)
    raw = models.JSONField(default=dict, blank=True)
    synced_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["name", "deal_number"]

    def __str__(self):
        return f"{self.deal_number} {self.name}"


class UpyaOfferDeal(models.Model):
    """The fixed-price Upya deal for one phone, plan length and price version. Used only once VERIFIED."""

    DRAFT, SENDING, CHECKING = "draft", "sending", "checking"
    VERIFIED, DIFFERENT, FAILED = "verified", "different", "failed"
    STATUS_CHOICES = [(DRAFT, "Not in Upya"), (SENDING, "Sending"), (CHECKING, "Needs checking"), (VERIFIED, "Ready"),
                      (DIFFERENT, "Different in Upya"), (FAILED, "Refused by Upya")]

    offer = models.ForeignKey("deals.DeviceDeal", on_delete=models.PROTECT, related_name="upya_deals")
    term_months = models.PositiveIntegerField()
    pricing_version = models.PositiveIntegerField()
    product_reference = models.CharField(max_length=80)
    total = models.DecimalField(max_digits=14, decimal_places=2)
    deposit = models.DecimalField(max_digits=14, decimal_places=2)
    recurring = models.DecimalField(max_digits=14, decimal_places=2)
    every_days = models.PositiveIntegerField()
    upfront_days = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=DRAFT, db_index=True)
    deal_number = models.CharField(max_length=60, blank=True)
    deal_version = models.IntegerField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True, help_text="Safe summary only")
    last_request_id = models.CharField(max_length=80, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["offer", "term_months"]
        constraints = [models.UniqueConstraint(fields=["offer", "term_months", "pricing_version", "product_reference"],
                                               name="upya_offer_deal_once")]

    def __str__(self):
        return f"{self.offer_id}/{self.term_months}m v{self.pricing_version} [{self.status}]"


class UpyaConnectionCheck(models.Model):
    """What Upya actually answered when Tenga asked it to count each kind of record.

    This is the only evidence the app may use to say Upya is connected.
    Only counts and safe error codes are kept; no customer data.
    """

    checked_at = models.DateTimeField(default=timezone.now, db_index=True)
    trigger = models.CharField(max_length=20, blank=True, help_text="deploy, manual, command")
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    ok = models.BooleanField(default=False, help_text="Every required collection answered")
    results = models.JSONField(default=dict, blank=True, help_text="{collection: {ok, count, code, message}}")

    class Meta:
        ordering = ["-checked_at"]

    def __str__(self):
        return f"{self.checked_at:%Y-%m-%d %H:%M} {'ok' if self.ok else 'not verified'}"
