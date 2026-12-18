from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.numbering import next_code


class TimeStamped(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Lead(TimeStamped):
    class Source(models.TextChoices):
        WEBSITE = "website", "Website"
        INDIAMART = "indiamart", "IndiaMART"
        FACEBOOK = "facebook", "Facebook"
        INSTAGRAM = "instagram", "Instagram"
        GOOGLE_ADS = "google_ads", "Google Ads"
        GOOGLE_SEARCH = "google_search", "Google Search"
        LINKEDIN = "linkedin", "LinkedIn"
        JUSTDIAL = "justdial", "Justdial"
        TRADEINDIA = "tradeindia", "TradeIndia"
        WHATSAPP = "whatsapp", "WhatsApp"
        REFERRAL = "referral", "Referral"
        WALKIN = "walkin", "Walk-in"
        DIRECT = "direct", "Direct Call"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        NEW = "new", "New"
        CONTACTED = "contacted", "Contacted"
        INTERESTED = "interested", "Interested"
        FOLLOW_UP = "follow_up", "Follow-up"
        NEGOTIATION = "negotiation", "Negotiation"
        WON = "won", "Converted / Won"
        LOST = "lost", "Lost"

    class Heat(models.TextChoices):
        HOT = "hot", "Hot"
        WARM = "warm", "Warm"
        COLD = "cold", "Cold"

    lead_number = models.CharField(max_length=30, unique=True, editable=False)
    company_name = models.CharField(max_length=200)
    contact_person = models.CharField(max_length=150)
    mobile = models.CharField(max_length=15, db_index=True)
    alternate_mobile = models.CharField(max_length=15, blank=True)
    whatsapp = models.CharField(max_length=15, blank=True)
    email = models.EmailField(blank=True)
    state = models.CharField(max_length=80, blank=True)
    city = models.CharField(max_length=80, blank=True)
    pincode = models.CharField(max_length=10, blank=True)
    address = models.TextField(blank=True)
    source = models.CharField(max_length=40, default=Source.DIRECT, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW, db_index=True)
    heat = models.CharField(max_length=10, choices=Heat.choices, default=Heat.WARM, db_index=True)
    category = models.ForeignKey(
        "BusinessCategory", null=True, blank=True, on_delete=models.SET_NULL, related_name="leads"
    )
    campaign = models.ForeignKey(
        "Campaign", null=True, blank=True, on_delete=models.SET_NULL, related_name="leads"
    )
    campaign_name = models.CharField(max_length=160, blank=True)
    lead_type = models.CharField(max_length=80, blank=True)
    product_interest = models.CharField(max_length=200, blank=True)
    quantity_required = models.CharField(max_length=80, blank=True)
    expected_budget = models.CharField(max_length=80, blank=True)
    assigned_department = models.ForeignKey(
        "Department", null=True, blank=True, on_delete=models.SET_NULL, related_name="leads"
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="leads"
    )
    assigned_at = models.DateTimeField(null=True, blank=True, db_index=True)
    notes = models.TextField(blank=True)
    category_data = models.JSONField(default=dict, blank=True)
    next_follow_up = models.DateTimeField(null=True, blank=True, db_index=True)
    priority_score = models.PositiveSmallIntegerField(default=50)
    converted_dealer = models.ForeignKey(
        "customers.Customer", null=True, blank=True, on_delete=models.SET_NULL, related_name="from_leads"
    )
    lost_reason = models.CharField(max_length=255, blank=True)
    import_batch = models.ForeignKey(
        "LeadImportBatch", null=True, blank=True, on_delete=models.SET_NULL, related_name="leads"
    )
    import_row_number = models.PositiveIntegerField(null=True, blank=True)
    is_deleted = models.BooleanField(default=False, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="leads_created"
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "assigned_to"]),
            models.Index(fields=["source", "status"]),
            models.Index(fields=["mobile", "status"]),
            models.Index(fields=["category", "status", "created_at"]),
        ]

    def save(self, *args, **kwargs):
        if not self.lead_number:
            self.lead_number = next_code(Lead, "lead_number", "LD")
        if not self.whatsapp:
            self.whatsapp = self.mobile
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.lead_number} {self.company_name}"


class LeadSheetLink(models.Model):
    """Which Google Sheet row this lead came from, so edits can be written back."""

    lead = models.OneToOneField(Lead, on_delete=models.CASCADE, related_name="sheet_link")
    sheet_id = models.CharField(max_length=128)
    tab_name = models.CharField(max_length=100, default="Leads")
    row_number = models.PositiveIntegerField()
    sheet_hash = models.CharField(max_length=64, blank=True)
    app_updated_at = models.DateTimeField(null=True, blank=True)
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["sheet_id", "tab_name", "row_number"], name="enterprise_sheet_tab_row_uniq"),
        ]

    def __str__(self):
        return f"{self.lead_id} row {self.row_number}"


class LeadNote(TimeStamped):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="call_notes")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    body = models.TextField()

    class Meta:
        ordering = ["-created_at"]


class LeadFollowUp(TimeStamped):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="followups")
    due_at = models.DateTimeField(db_index=True)
    notes = models.CharField(max_length=255, blank=True)
    outcome = models.CharField(max_length=255, blank=True)
    next_due_at = models.DateTimeField(null=True, blank=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="lead_followups"
    )
    is_done = models.BooleanField(default=False, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["due_at"]


class Warehouse(TimeStamped):
    name = models.CharField(max_length=120)
    code = models.CharField(max_length=20, unique=True)
    city = models.CharField(max_length=80, blank=True)
    address = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.code} {self.name}"


class StockBalance(TimeStamped):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE, related_name="balances")
    product = models.ForeignKey("products.Product", on_delete=models.CASCADE, related_name="stock_balances")
    qty = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    class Meta:
        unique_together = ("warehouse", "product")
        indexes = [models.Index(fields=["product", "warehouse"])]

    def __str__(self):
        return f"{self.warehouse.code} {self.product.product_code} = {self.qty}"


class StockMovement(TimeStamped):
    class Kind(models.TextChoices):
        IN = "in", "Stock In"
        OUT = "out", "Stock Out"
        TRANSFER = "transfer", "Transfer"

    movement_number = models.CharField(max_length=30, unique=True, editable=False)
    kind = models.CharField(max_length=20, choices=Kind.choices, db_index=True)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="movements")
    to_warehouse = models.ForeignKey(
        Warehouse, null=True, blank=True, on_delete=models.PROTECT, related_name="incoming_transfers"
    )
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="movements")
    qty = models.DecimalField(max_digits=14, decimal_places=2)
    reference = models.CharField(max_length=80, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.movement_number:
            self.movement_number = next_code(StockMovement, "movement_number", "STK")
        super().save(*args, **kwargs)


class SerialNumber(TimeStamped):
    class Status(models.TextChoices):
        IN_STOCK = "in_stock", "In Stock"
        SOLD = "sold", "Sold"
        TRANSFERRED = "transferred", "Transferred"
        DEFECTIVE = "defective", "Defective"
        WARRANTY = "warranty", "In Warranty Claim"

    serial = models.CharField(max_length=80, unique=True, db_index=True)
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="serials")
    warehouse = models.ForeignKey(Warehouse, null=True, blank=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_STOCK, db_index=True)
    dealer = models.ForeignKey("customers.Customer", null=True, blank=True, on_delete=models.SET_NULL)
    invoice = models.ForeignKey("invoices.ProformaInvoice", null=True, blank=True, on_delete=models.SET_NULL)
    batch = models.ForeignKey("ProductBatch", null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-created_at"]


class ProductBatch(TimeStamped):
    product = models.ForeignKey("products.Product", on_delete=models.CASCADE, related_name="batches")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE, related_name="batches")
    batch_no = models.CharField(max_length=60, db_index=True)
    mfg_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    qty = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    class Meta:
        unique_together = ("product", "warehouse", "batch_no")
        ordering = ["-created_at"]


class PurchaseOrder(TimeStamped):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Sent"
        APPROVED = "approved", "Approved"
        RECEIVED = "received", "Received"
        CLOSED = "closed", "Closed"

    po_number = models.CharField(max_length=30, unique=True, editable=False)
    vendor = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="purchase_orders")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True)
    po_date = models.DateField(default=timezone.localdate)
    expected_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    gst_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    grand_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="pos_approved"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="pos_created"
    )

    class Meta:
        ordering = ["-po_date", "-id"]

    def save(self, *args, **kwargs):
        if not self.po_number:
            self.po_number = next_code(PurchaseOrder, "po_number", "PO")
        super().save(*args, **kwargs)

    def recalculate(self):
        sub = Decimal("0")
        gst = Decimal("0")
        for item in self.items.all():
            line = Decimal(item.qty) * Decimal(item.rate)
            sub += line
            gst += line * Decimal(item.gst or 0) / Decimal("100")
        self.subtotal = sub.quantize(Decimal("0.01"))
        self.gst_amount = gst.quantize(Decimal("0.01"))
        self.grand_total = (sub + gst).quantize(Decimal("0.01"))


class PurchaseOrderItem(models.Model):
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT)
    qty = models.DecimalField(max_digits=12, decimal_places=2)
    rate = models.DecimalField(max_digits=12, decimal_places=2)
    gst = models.DecimalField(max_digits=5, decimal_places=2, default=18)
    received_qty = models.DecimalField(max_digits=12, decimal_places=2, default=0)


class GoodsReceipt(TimeStamped):
    grn_number = models.CharField(max_length=30, unique=True, editable=False)
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name="grns")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    received_date = models.DateField(default=timezone.localdate)
    notes = models.CharField(max_length=255, blank=True)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-received_date", "-id"]

    def save(self, *args, **kwargs):
        if not self.grn_number:
            self.grn_number = next_code(GoodsReceipt, "grn_number", "GRN")
        super().save(*args, **kwargs)


class GoodsReceiptItem(models.Model):
    grn = models.ForeignKey(GoodsReceipt, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT)
    qty = models.DecimalField(max_digits=12, decimal_places=2)
    serials_text = models.TextField(blank=True, help_text="Comma or newline separated serials")


class PurchaseBill(TimeStamped):
    bill_number = models.CharField(max_length=60)
    vendor = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="purchase_bills")
    purchase_order = models.ForeignKey(PurchaseOrder, null=True, blank=True, on_delete=models.SET_NULL)
    bill_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    gst_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    paid_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-bill_date"]
        unique_together = ("vendor", "bill_number")

    @property
    def balance(self):
        return (Decimal(self.amount) + Decimal(self.gst_amount) - Decimal(self.paid_amount)).quantize(Decimal("0.01"))


class VendorPayment(TimeStamped):
    class Mode(models.TextChoices):
        CASH = "cash", "Cash"
        UPI = "upi", "UPI"
        BANK = "bank", "Bank Transfer"
        CHEQUE = "cheque", "Cheque"

    payment_number = models.CharField(max_length=30, unique=True, editable=False)
    vendor = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="vendor_payments")
    bill = models.ForeignKey(PurchaseBill, null=True, blank=True, on_delete=models.SET_NULL, related_name="payments")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    mode = models.CharField(max_length=20, choices=Mode.choices, default=Mode.BANK)
    paid_on = models.DateField(default=timezone.localdate)
    reference = models.CharField(max_length=80, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    def save(self, *args, **kwargs):
        if not self.payment_number:
            self.payment_number = next_code(VendorPayment, "payment_number", "VP")
        super().save(*args, **kwargs)


class Payment(TimeStamped):
    class Mode(models.TextChoices):
        CASH = "cash", "Cash"
        UPI = "upi", "UPI"
        BANK = "bank", "Bank Transfer"
        CHEQUE = "cheque", "Cheque"

    class Kind(models.TextChoices):
        ADVANCE = "advance", "Advance"
        PARTIAL = "partial", "Partial"
        FULL = "full", "Full"

    receipt_number = models.CharField(max_length=30, unique=True, editable=False)
    customer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="payments")
    invoice = models.ForeignKey(
        "invoices.ProformaInvoice", null=True, blank=True, on_delete=models.SET_NULL, related_name="payments"
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    mode = models.CharField(max_length=20, choices=Mode.choices, default=Mode.UPI)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.PARTIAL)
    received_on = models.DateField(default=timezone.localdate, db_index=True)
    reference = models.CharField(max_length=80, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-received_on", "-id"]
        indexes = [models.Index(fields=["customer", "received_on"])]

    def save(self, *args, **kwargs):
        if not self.receipt_number:
            self.receipt_number = next_code(Payment, "receipt_number", "RCT")
        super().save(*args, **kwargs)


class Department(models.Model):
    name = models.CharField(max_length=120, unique=True)
    code = models.CharField(max_length=40, blank=True, db_index=True)
    description = models.CharField(max_length=255, blank=True)
    category = models.ForeignKey(
        "BusinessCategory", null=True, blank=True, on_delete=models.SET_NULL, related_name="sales_teams"
    )
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class EmployeeProfile(TimeStamped):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="hr_profile")
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL)
    designation = models.CharField(max_length=120, blank=True)
    joining_date = models.DateField(null=True, blank=True)
    salary = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    aadhaar_number = models.CharField(max_length=12, blank=True)
    pan_number = models.CharField(max_length=10, blank=True)
    bank_account = models.CharField(max_length=30, blank=True)
    bank_ifsc = models.CharField(max_length=15, blank=True)

    def __str__(self):
        return self.user.name


class EmployeeDocument(TimeStamped):
    class Kind(models.TextChoices):
        AADHAAR = "aadhaar", "Aadhaar"
        PAN = "pan", "PAN"
        RESUME = "resume", "Resume"
        OFFER = "offer", "Offer Letter"
        EXPERIENCE = "experience", "Experience Letter"
        OTHER = "other", "Other"

    profile = models.ForeignKey(EmployeeProfile, on_delete=models.CASCADE, related_name="documents")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    title = models.CharField(max_length=120, blank=True)
    file = models.FileField(upload_to="hr_docs/")


class LeaveBalance(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="leave_balances")
    year = models.PositiveIntegerField()
    casual = models.DecimalField(max_digits=5, decimal_places=1, default=12)
    sick = models.DecimalField(max_digits=5, decimal_places=1, default=8)
    earned = models.DecimalField(max_digits=5, decimal_places=1, default=15)

    class Meta:
        unique_together = ("user", "year")


class LeaveRequest(TimeStamped):
    class Kind(models.TextChoices):
        CASUAL = "casual", "Casual Leave"
        SICK = "sick", "Sick Leave"
        EARNED = "earned", "Earned Leave"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        MANAGER_APPROVED = "manager_approved", "Manager Approved"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    request_number = models.CharField(max_length=30, unique=True, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="leave_requests")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    start_date = models.DateField()
    end_date = models.DateField()
    days = models.DecimalField(max_digits=5, decimal_places=1, default=1)
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    manager_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="leave_mgr_reviews"
    )
    admin_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="leave_admin_reviews"
    )
    review_note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.request_number:
            self.request_number = next_code(LeaveRequest, "request_number", "LV")
        super().save(*args, **kwargs)


class SalaryStructure(TimeStamped):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="salary_structure")
    basic = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    hra = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    incentive = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    pf_percent = models.DecimalField(max_digits=5, decimal_places=2, default=12)
    esi_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0.75)
    tds_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)


class PayrollRun(TimeStamped):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PROCESSED = "processed", "Processed"

    year = models.PositiveIntegerField()
    month = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    processed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    processed_at = models.DateTimeField(null=True, blank=True)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        unique_together = ("year", "month")
        ordering = ["-year", "-month"]


class Payslip(TimeStamped):
    payroll_run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name="payslips")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="payslips")
    basic = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    hra = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    incentive = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    bonus = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    pf = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    esi = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tds = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gross = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        unique_together = ("payroll_run", "user")


class WarrantyRegistration(TimeStamped):
    serial = models.CharField(max_length=80, unique=True)
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT)
    dealer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="warranties")
    customer_name = models.CharField(max_length=150)
    customer_mobile = models.CharField(max_length=15)
    purchase_date = models.DateField()
    warranty_start = models.DateField()
    warranty_end = models.DateField(db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["dealer", "warranty_end"])]


class WarrantyClaim(TimeStamped):
    class Status(models.TextChoices):
        SUBMITTED = "submitted", "Submitted"
        UNDER_REVIEW = "under_review", "Under Review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        COMPLETED = "completed", "Completed"

    claim_number = models.CharField(max_length=30, unique=True, editable=False)
    registration = models.ForeignKey(WarrantyRegistration, on_delete=models.PROTECT, related_name="claims")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED, db_index=True)
    issue = models.TextField()
    resolution = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.claim_number:
            self.claim_number = next_code(WarrantyClaim, "claim_number", "WC")
        super().save(*args, **kwargs)


class ServiceTicket(TimeStamped):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        ASSIGNED = "assigned", "Assigned"
        IN_PROGRESS = "in_progress", "In Progress"
        WAITING = "waiting", "Waiting Parts"
        CLOSED = "closed", "Closed"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"

    ticket_number = models.CharField(max_length=30, unique=True, editable=False)
    dealer = models.ForeignKey("customers.Customer", null=True, blank=True, on_delete=models.SET_NULL)
    customer_name = models.CharField(max_length=150)
    customer_mobile = models.CharField(max_length=15, blank=True)
    product = models.ForeignKey("products.Product", null=True, blank=True, on_delete=models.SET_NULL)
    serial = models.CharField(max_length=80, blank=True)
    complaint = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN, db_index=True)
    priority = models.CharField(max_length=20, choices=Priority.choices, default=Priority.MEDIUM)
    technician = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="service_tickets"
    )
    origin = models.CharField(max_length=20, default="internal")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="tickets_created"
    )

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.ticket_number:
            self.ticket_number = next_code(ServiceTicket, "ticket_number", "SRV")
        super().save(*args, **kwargs)


class TicketUpdate(TimeStamped):
    ticket = models.ForeignKey(ServiceTicket, on_delete=models.CASCADE, related_name="updates")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    body = models.TextField()
    status = models.CharField(max_length=20, blank=True)


class WorkTask(TimeStamped):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        IN_PROGRESS = "in_progress", "In Progress"
        COMPLETED = "completed", "Completed"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"

    task_number = models.CharField(max_length=30, unique=True, editable=False)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="assigned_tasks"
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="created_tasks"
    )
    due_date = models.DateField(db_index=True)
    priority = models.CharField(max_length=20, choices=Priority.choices, default=Priority.MEDIUM)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)

    class Meta:
        ordering = ["due_date", "-priority"]
        indexes = [models.Index(fields=["assigned_to", "status"])]

    def save(self, *args, **kwargs):
        if not self.task_number:
            self.task_number = next_code(WorkTask, "task_number", "TSK")
        super().save(*args, **kwargs)

    @property
    def is_overdue(self):
        return self.status != self.Status.COMPLETED and self.due_date < timezone.localdate()


class TaskComment(TimeStamped):
    task = models.ForeignKey(WorkTask, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    body = models.TextField()


class DocFolder(TimeStamped):
    class Kind(models.TextChoices):
        COMPANY = "company", "Company Documents"
        EMPLOYEE = "employee", "Employee Documents"
        DEALER = "dealer", "Dealer Documents"
        VENDOR = "vendor", "Vendor Documents"

    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=20, choices=Kind.choices, db_index=True)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="children")

    class Meta:
        unique_together = ("kind", "name", "parent")
        ordering = ["kind", "name"]


class ManagedDocument(TimeStamped):
    folder = models.ForeignKey(DocFolder, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(max_length=200, db_index=True)
    file = models.FileField(upload_to="dms/")
    version = models.PositiveIntegerField(default=1)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]


class DocumentVersion(TimeStamped):
    document = models.ForeignKey(ManagedDocument, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    file = models.FileField(upload_to="dms/versions/")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        unique_together = ("document", "version")
        ordering = ["-version"]


class Notification(TimeStamped):
    class Kind(models.TextChoices):
        LEAD = "lead", "New Lead"
        FOLLOW_UP = "follow_up", "Follow-up Due"
        PAYMENT = "payment", "Payment Due"
        LEAVE = "leave", "Leave Request"
        STOCK = "stock", "Low Stock"
        WARRANTY = "warranty", "Warranty Claim"
        TASK = "task", "Task"
        SERVICE = "service", "Service Ticket"
        IMPORT = "import", "Bulk Import"
        ASSIGN = "assign", "Lead Assignment"
        CONVERT = "convert", "Lead Converted"
        SYSTEM = "system", "System"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.SYSTEM, db_index=True)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    link = models.CharField(max_length=255, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    email_sent = models.BooleanField(default=False)
    whatsapp_hint = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "is_read", "-created_at"])]


class BusinessCategory(TimeStamped):
    name = models.CharField(max_length=80)
    slug = models.SlugField(max_length=40, unique=True)
    description = models.CharField(max_length=255, blank=True)
    field_schema = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class LeadCustomField(TimeStamped):
    class FieldType(models.TextChoices):
        TEXT = "text", "Text"
        NUMBER = "number", "Number"
        SELECT = "select", "Select"
        DATE = "date", "Date"
        TEXTAREA = "textarea", "Textarea"

    category = models.ForeignKey(BusinessCategory, on_delete=models.CASCADE, related_name="custom_fields")
    key = models.SlugField(max_length=60)
    label = models.CharField(max_length=120)
    field_type = models.CharField(max_length=20, choices=FieldType.choices, default=FieldType.TEXT)
    options = models.JSONField(default=list, blank=True)
    is_required = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        unique_together = ("category", "key")
        ordering = ["sort_order", "id"]


class LeadSource(TimeStamped):
    name = models.CharField(max_length=80)
    code = models.SlugField(max_length=40, unique=True)
    is_active = models.BooleanField(default=True, db_index=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class Campaign(TimeStamped):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        COMPLETED = "completed", "Completed"

    campaign_number = models.CharField(max_length=30, unique=True, editable=False)
    name = models.CharField(max_length=160)
    category = models.ForeignKey(BusinessCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name="campaigns")
    platform = models.CharField(max_length=40, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    marketing_employee = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="campaigns"
    )
    budget = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.campaign_number:
            self.campaign_number = next_code(Campaign, "campaign_number", "CMP")
        super().save(*args, **kwargs)


class LeadAssignment(TimeStamped):
    class Source(models.TextChoices):
        MANUAL = "manual", "Manual / reassignment"
        SELF = "self", "Self-assignment on create"
        BULK = "bulk", "Bulk assignment"
        IMPORT = "import", "Excel / bulk import"
        AUTO_RULE = "auto_rule", "Automatic assignment rule"

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="assignments")
    previous_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="lead_unassignments"
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="lead_assignments"
    )
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL)
    remarks = models.CharField(max_length=255, blank=True)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.MANUAL, db_index=True)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="lead_assignment_actions"
    )


class LeadActivity(TimeStamped):
    class Kind(models.TextChoices):
        CREATED = "created", "Lead Created"
        ASSIGNED = "assigned", "Lead Assigned"
        CALL = "call", "Call Activity"
        WHATSAPP = "whatsapp", "WhatsApp Activity"
        EMAIL = "email", "Email Activity"
        FOLLOWUP = "followup", "Follow-up Scheduled"
        STATUS = "status", "Status Changed"
        NOTE = "note", "Remarks Added"
        QUOTATION = "quotation", "Quotation Created"
        CONVERTED = "converted", "Lead Converted"
        IMPORT = "import", "Imported"

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="activities")
    kind = models.CharField(max_length=20, choices=Kind.choices, db_index=True)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)


class LeadStatusHistory(TimeStamped):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="status_history")
    previous_status = models.CharField(max_length=20, blank=True)
    new_status = models.CharField(max_length=20)
    remarks = models.CharField(max_length=255, blank=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-created_at"]


class LeadImportBatch(TimeStamped):
    class Status(models.TextChoices):
        PREVIEW = "preview", "Preview"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    class DuplicateMode(models.TextChoices):
        SKIP = "skip", "Skip Duplicate"
        UPDATE = "update", "Update Existing"
        CREATE_NEW = "create_new", "Import as New"

    batch_number = models.CharField(max_length=30, unique=True, editable=False)
    category = models.ForeignKey(BusinessCategory, null=True, blank=True, on_delete=models.SET_NULL)
    source = models.CharField(max_length=40, blank=True)
    campaign = models.ForeignKey(Campaign, null=True, blank=True, on_delete=models.SET_NULL)
    campaign_name = models.CharField(max_length=160, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="lead_imports")
    file_name = models.CharField(max_length=255, blank=True)
    duplicate_mode = models.CharField(max_length=20, choices=DuplicateMode.choices, default=DuplicateMode.SKIP)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PREVIEW, db_index=True)
    total_rows = models.PositiveIntegerField(default=0)
    success_count = models.PositiveIntegerField(default=0)
    duplicate_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    column_map = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.batch_number:
            self.batch_number = next_code(LeadImportBatch, "batch_number", "IMP")
        super().save(*args, **kwargs)


class LeadImportRow(TimeStamped):
    class Status(models.TextChoices):
        VALID = "valid", "Valid"
        DUPLICATE = "duplicate", "Duplicate"
        FAILED = "failed", "Failed"
        IMPORTED = "imported", "Imported"
        UPDATED = "updated", "Updated"
        SKIPPED = "skipped", "Skipped"

    batch = models.ForeignKey(LeadImportBatch, on_delete=models.CASCADE, related_name="rows")
    row_number = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, db_index=True)
    error = models.CharField(max_length=255, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["row_number"]


class LeadConversion(TimeStamped):
    class Kind(models.TextChoices):
        DEALER = "dealer", "Dealer"
        COUNSELLING = "counselling", "Counselling / Admission"

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="conversions")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    dealer = models.ForeignKey("customers.Customer", null=True, blank=True, on_delete=models.SET_NULL)
    student_name = models.CharField(max_length=150, blank=True)
    course = models.CharField(max_length=160, blank=True)
    institute = models.CharField(max_length=160, blank=True)
    notes = models.TextField(blank=True)
    converted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)


class LeadAssignmentRule(TimeStamped):
    name = models.CharField(max_length=120)
    category = models.ForeignKey(BusinessCategory, null=True, blank=True, on_delete=models.SET_NULL)
    source = models.CharField(max_length=40, blank=True)
    city = models.CharField(max_length=80, blank=True)
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="assignment_rules"
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-created_at"]


class CounsellingAdmission(TimeStamped):
    lead = models.OneToOneField(Lead, on_delete=models.PROTECT, related_name="admission")
    student_name = models.CharField(max_length=150)
    parent_name = models.CharField(max_length=150, blank=True)
    student_mobile = models.CharField(max_length=15, blank=True)
    parent_mobile = models.CharField(max_length=15, blank=True)
    email = models.EmailField(blank=True)
    course = models.CharField(max_length=160, blank=True)
    institute = models.CharField(max_length=160, blank=True)
    session = models.CharField(max_length=40, blank=True)
    city = models.CharField(max_length=80, blank=True)
    state = models.CharField(max_length=80, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)


class LeadCall(TimeStamped):
    """Manual or verified telephony call against an existing lead. Duration stays empty unless provided."""

    class CallType(models.TextChoices):
        OUTGOING = "outgoing", "Outgoing"
        INCOMING = "incoming", "Incoming"

    class Outcome(models.TextChoices):
        CONNECTED = "connected", "Connected"
        NOT_CONNECTED = "not_connected", "Not Connected"
        BUSY = "busy", "Busy"
        NO_ANSWER = "no_answer", "No Answer"
        SWITCHED_OFF = "switched_off", "Switched Off"
        WRONG_NUMBER = "wrong_number", "Wrong Number"
        INTERESTED = "interested", "Interested"
        NOT_INTERESTED = "not_interested", "Not Interested"
        CALLBACK = "callback", "Call Back Requested"

    class Source(models.TextChoices):
        MANUAL = "manual", "Manual log"
        TELEPHONY = "telephony", "Verified telephony"

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="calls")
    employee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lead_calls"
    )
    called_at = models.DateTimeField(db_index=True)
    duration_seconds = models.PositiveIntegerField(
        null=True, blank=True, help_text="Only store verified or user-entered duration. Never invent."
    )
    call_type = models.CharField(max_length=20, choices=CallType.choices, default=CallType.OUTGOING)
    outcome = models.CharField(max_length=30, choices=Outcome.choices, db_index=True)
    notes = models.TextField(blank=True)
    next_follow_up = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.MANUAL)
    verified = models.BooleanField(default=False)

    class Meta:
        ordering = ["-called_at"]
        indexes = [models.Index(fields=["employee", "called_at"]), models.Index(fields=["lead", "called_at"])]


class SalesTarget(TimeStamped):
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sales_targets")
    month = models.DateField(help_text="First day of the month")
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    category = models.ForeignKey(BusinessCategory, null=True, blank=True, on_delete=models.SET_NULL)
    lead_target = models.PositiveIntegerField(default=0)
    call_target = models.PositiveIntegerField(default=0, help_text="Monthly total calls target")
    daily_call_target = models.PositiveIntegerField(default=0)
    connected_call_target = models.PositiveIntegerField(default=0)
    hot_lead_target = models.PositiveIntegerField(default=0)
    followup_target = models.PositiveIntegerField(default=0)
    conversion_target = models.PositiveIntegerField(default=0)
    revenue_target = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    collection_target = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    hot_lead_sla_hours = models.PositiveIntegerField(default=24)

    class Meta:
        unique_together = ("employee", "month", "category")
        ordering = ["-month", "employee_id"]
