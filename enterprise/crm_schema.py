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
        {"key": "customer_type", "label": "Dealer / Distributor / Retail Customer", "type": "select", "options": ["Dealer", "Distributor", "Retail Customer"]},
        {"key": "business_name", "label": "Business Name", "type": "text"},
        {"key": "scooter_model", "label": "Interested Scooter Model", "type": "text"},
        {"key": "expected_quantity", "label": "Expected Quantity", "type": "text"},
        {"key": "investment_capacity", "label": "Investment Capacity", "type": "text"},
        {"key": "dealership_experience", "label": "Existing Dealership Experience", "type": "text"},
        {"key": "showroom_availability", "label": "Shop / Showroom Availability", "type": "select", "options": ["Yes", "No", "Planning"]},
        {"key": "preferred_location", "label": "Preferred Location", "type": "text"},
        {"key": "monthly_sales_expectation", "label": "Monthly Sales Expectation", "type": "text"},
    ],
    "battery": [
        {"key": "customer_type", "label": "Customer / Dealer / OEM / Distributor", "type": "select", "options": ["Customer", "Dealer", "OEM", "Distributor"]},
        {"key": "battery_type", "label": "Battery Type", "type": "text"},
        {"key": "voltage", "label": "Voltage", "type": "text"},
        {"key": "capacity_ah", "label": "Capacity (Ah)", "type": "text"},
        {"key": "battery_application", "label": "Battery Application", "type": "text"},
        {"key": "required_quantity", "label": "Required Quantity", "type": "text"},
        {"key": "monthly_requirement", "label": "Monthly Requirement", "type": "text"},
        {"key": "target_price", "label": "Target Price", "type": "text"},
        {"key": "technical_requirements", "label": "Technical Requirements", "type": "textarea"},
    ],
    "cell": [
        {"key": "customer_type", "label": "Customer / Manufacturer / Wholesaler / Distributor", "type": "select", "options": ["Customer", "Manufacturer", "Wholesaler", "Distributor"]},
        {"key": "cell_chemistry", "label": "Cell Chemistry", "type": "text"},
        {"key": "cell_model", "label": "Cell Model", "type": "text"},
        {"key": "cell_capacity_mah", "label": "Cell Capacity (mAh)", "type": "text"},
        {"key": "cell_voltage", "label": "Cell Voltage", "type": "text"},
        {"key": "required_quantity", "label": "Required Quantity", "type": "text"},
        {"key": "monthly_requirement", "label": "Monthly Requirement", "type": "text"},
        {"key": "application", "label": "Application", "type": "text"},
        {"key": "target_price", "label": "Target Price", "type": "text"},
    ],
    "counselling": [
        {"key": "student_name", "label": "Student Name", "type": "text"},
        {"key": "parent_name", "label": "Parent / Guardian Name", "type": "text"},
        {"key": "student_mobile", "label": "Student Mobile Number", "type": "text"},
        {"key": "parent_mobile", "label": "Parent Mobile Number", "type": "text"},
        {"key": "student_email", "label": "Email", "type": "text"},
        {"key": "student_state", "label": "State", "type": "text"},
        {"key": "student_city", "label": "City", "type": "text"},
        {"key": "qualification", "label": "Qualification", "type": "text"},
        {"key": "interested_course", "label": "Interested Course", "type": "text"},
        {"key": "academic_session", "label": "Academic Session", "type": "text"},
        {"key": "education_institute", "label": "Education Institute", "type": "text"},
        {"key": "counselling_requirement", "label": "Counselling Requirement", "type": "textarea"},
        {"key": "preferred_counselling_date", "label": "Preferred Counselling Date", "type": "date"},
    ],
}

CATEGORIES = [
    ("scooter", "Scooter", "EV scooter dealership and retail enquiries"),
    ("battery", "Battery", "Battery OEM, dealer and customer enquiries"),
    ("cell", "Cell", "Cell manufacturer, wholesaler and distributor enquiries"),
    ("counselling", "Counselling", "Education counselling and admission enquiries"),
]

TEAMS = [
    ("scooter", "Scooter Sales Team", "scooter-sales"),
    ("battery", "Battery Sales Team", "battery-sales"),
    ("cell", "Cell Sales Team", "cell-sales"),
    ("counselling", "Counselling Team", "counselling-team"),
]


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
    for slug, team_name, code in TEAMS:
        Department.objects.update_or_create(
            name=team_name,
            defaults={"code": code, "category": cats[slug], "is_active": True, "description": team_name},
        )
    return cats
