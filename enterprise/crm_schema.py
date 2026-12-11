DEFAULT_SOURCES = [
    ("indiamart", "IndiaMART"),
    ("facebook", "Facebook"),
    ("instagram", "Instagram"),
    ("google_ads", "Google Ads"),
    ("google_search", "Google Search"),
    ("website", "Website"),
    ("justdial", "Justdial"),
    ("tradeindia", "TradeIndia"),
    ("whatsapp", "WhatsApp"),
    ("direct", "Direct Call"),
    ("referral", "Referral"),
    ("walkin", "Walk-in"),
    ("other", "Other"),
]

COMMON_LEAD_FIELDS = [
    {"key": "company_name", "label": "Company / Customer Name", "required": True},
    {"key": "contact_person", "label": "Contact Person", "required": True},
    {"key": "mobile", "label": "Mobile Number", "required": True},
    {"key": "alternate_mobile", "label": "Alternate Mobile Number"},
    {"key": "whatsapp", "label": "WhatsApp Number"},
    {"key": "email", "label": "Email Address"},
    {"key": "city", "label": "City"},
    {"key": "state", "label": "State"},
    {"key": "pincode", "label": "Pincode"},
    {"key": "address", "label": "Complete Address"},
    {"key": "lead_type", "label": "Lead Type"},
    {"key": "product_interest", "label": "Product Interest"},
    {"key": "quantity_required", "label": "Quantity Required"},
    {"key": "expected_budget", "label": "Expected Budget"},
    {"key": "heat", "label": "Lead Priority"},
    {"key": "notes", "label": "Remarks"},
]

CATEGORY_SCHEMAS = {
    "scooter": [
        {"key": "scooter_model", "label": "Scooter Model", "type": "text", "required": True},
        {"key": "expected_quantity", "label": "Quantity", "type": "text", "required": True},
        {"key": "investment_capacity", "label": "Investment Budget", "type": "text", "required": True},
        {"key": "showroom_availability", "label": "Showroom Availability", "type": "select", "options": ["Yes", "No", "Planning"], "required": True},
        {"key": "customer_type", "label": "Dealer / Distributor / Retail Customer", "type": "select", "options": ["Dealer", "Distributor", "Retail Customer"]},
        {"key": "business_name", "label": "Business Name", "type": "text"},
        {"key": "dealership_experience", "label": "Existing Dealership Experience", "type": "text"},
        {"key": "preferred_location", "label": "Preferred Location", "type": "text"},
        {"key": "monthly_sales_expectation", "label": "Monthly Sales Expectation", "type": "text"},
    ],
    "battery": [
        {"key": "battery_type", "label": "Battery Type", "type": "text", "required": True},
        {"key": "voltage", "label": "Voltage", "type": "text", "required": True},
        {"key": "capacity_ah", "label": "Capacity (Ah)", "type": "text", "required": True},
        {"key": "battery_application", "label": "Application", "type": "text", "required": True},
        {"key": "oem_requirement", "label": "OEM Requirement", "type": "text", "required": True},
        {"key": "customer_type", "label": "Customer / Dealer / OEM / Distributor", "type": "select", "options": ["Customer", "Dealer", "OEM", "Distributor"]},
        {"key": "required_quantity", "label": "Required Quantity", "type": "text"},
        {"key": "monthly_requirement", "label": "Monthly Requirement", "type": "text"},
        {"key": "target_price", "label": "Target Price", "type": "text"},
        {"key": "technical_requirements", "label": "Technical Requirements", "type": "textarea"},
    ],
    "cell": [
        {"key": "cell_chemistry", "label": "Cell Chemistry", "type": "text", "required": True},
        {"key": "cell_capacity_mah", "label": "Capacity (mAh)", "type": "text", "required": True},
        {"key": "cell_type", "label": "Cell Type", "type": "text", "required": True},
        {"key": "required_quantity", "label": "Required Quantity", "type": "text", "required": True},
        {"key": "application", "label": "Application", "type": "text", "required": True},
        {"key": "customer_type", "label": "Customer / Manufacturer / Wholesaler / Distributor", "type": "select", "options": ["Customer", "Manufacturer", "Wholesaler", "Distributor"]},
        {"key": "cell_model", "label": "Cell Model", "type": "text"},
        {"key": "cell_voltage", "label": "Cell Voltage", "type": "text"},
        {"key": "monthly_requirement", "label": "Monthly Requirement", "type": "text"},
        {"key": "target_price", "label": "Target Price", "type": "text"},
    ],
    "spare_parts": [
        {"key": "part_name", "label": "Part Name", "type": "text", "required": True},
        {"key": "part_category", "label": "Part Category", "type": "text", "required": True},
        {"key": "part_number", "label": "Part Number", "type": "text", "required": True},
        {"key": "required_quantity", "label": "Required Quantity", "type": "text", "required": True},
        {"key": "vehicle_compatibility", "label": "Vehicle Compatibility", "type": "text", "required": True},
        {"key": "budget", "label": "Budget", "type": "text", "required": True},
    ],
    "counselling": [
        {"key": "student_name", "label": "Student Name", "type": "text", "required": True},
        {"key": "parent_name", "label": "Parent Name", "type": "text", "required": True},
        {"key": "interested_course", "label": "Course Interested", "type": "text", "required": True},
        {"key": "qualification", "label": "Qualification", "type": "text", "required": True},
        {"key": "student_city", "label": "City", "type": "text", "required": True},
        {"key": "academic_session", "label": "Admission Session", "type": "text", "required": True},
        {"key": "student_mobile", "label": "Student Mobile Number", "type": "text"},
        {"key": "parent_mobile", "label": "Parent Mobile Number", "type": "text"},
        {"key": "student_email", "label": "Email", "type": "text"},
        {"key": "student_state", "label": "State", "type": "text"},
        {"key": "education_institute", "label": "Education Institute", "type": "text"},
        {"key": "counselling_requirement", "label": "Counselling Requirement", "type": "textarea"},
        {"key": "preferred_counselling_date", "label": "Preferred Counselling Date", "type": "date"},
    ],
}

CATEGORIES = [
    ("scooter", "Scooter", "EV scooter dealership and retail enquiries"),
    ("battery", "Battery", "Battery OEM, dealer and customer enquiries"),
    ("cell", "Cells", "Cell manufacturer, wholesaler and distributor enquiries"),
    ("spare_parts", "Spare Parts", "Spare parts and accessories enquiries"),
    ("counselling", "Counselling", "Education counselling and admission enquiries"),
]

PRODUCT_SLUGS = [slug for slug, _n, _d in CATEGORIES]


def required_schema_fields(slug):
    return [f for f in CATEGORY_SCHEMAS.get(slug) or [] if f.get("required")]


def missing_required_category_fields(slug, data):
    data = data or {}
    missing = []
    for f in required_schema_fields(slug):
        if not str(data.get(f["key"]) or "").strip():
            missing.append(f["label"])
    return missing


def seed_crm():
    from .models import BusinessCategory, Department, LeadSource

    cats = {}
    for i, (slug, name, desc) in enumerate(CATEGORIES, start=1):
        cat, _ = BusinessCategory.objects.update_or_create(
            slug=slug,
            defaults={
                "name": name,
                "description": desc,
                "field_schema": CATEGORY_SCHEMAS[slug],
                "is_active": True,
                "sort_order": i,
            },
        )
        cats[slug] = cat
    for i, (code, name) in enumerate(DEFAULT_SOURCES, start=1):
        LeadSource.objects.update_or_create(
            code=code,
            defaults={"name": name, "is_active": True, "sort_order": i},
        )
    from django.db.models import Q

    dept = Department.objects.filter(Q(code="sales-team") | Q(name="Sales Team")).first()
    if dept:
        dept.code = "sales-team"
        dept.name = "Sales Team"
        dept.category = None
        dept.is_active = True
        dept.description = "Shared sales team for all product categories"
        dept.save()
    else:
        Department.objects.create(
            code="sales-team",
            name="Sales Team",
            category=None,
            is_active=True,
            description="Shared sales team for all product categories",
        )
    return cats
