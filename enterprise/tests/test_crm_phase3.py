from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook, load_workbook
from rest_framework.test import APITestCase

from accounts.models import User
from enterprise.crm_schema import CATEGORIES, CATEGORY_SCHEMAS, seed_crm
from enterprise.models import BusinessCategory, Lead, LeadAssignment


CATEGORY_PAYLOADS = {
    "scooter": {
        "scooter_model": "S1 Pro",
        "expected_quantity": "4",
        "investment_capacity": "8L",
        "showroom_availability": "Yes",
    },
    "battery": {
        "battery_type": "Lithium",
        "voltage": "48V",
        "capacity_ah": "30",
        "battery_application": "EV",
        "oem_requirement": "Yes",
    },
    "cell": {
        "cell_chemistry": "NMC",
        "cell_capacity_mah": "5000",
        "cell_type": "Cylindrical",
        "required_quantity": "1000",
        "application": "Pack",
    },
    "spare_parts": {
        "part_name": "Controller",
        "part_category": "Electrical",
        "part_number": "SP-01",
        "required_quantity": "10",
        "vehicle_compatibility": "S1",
        "budget": "25000",
    },
    "counselling": {
        "student_name": "Asha",
        "parent_name": "Ramesh",
        "interested_course": "B.Tech",
        "qualification": "12th",
        "student_city": "Jaipur",
        "academic_session": "2026",
    },
}


def _xlsx(headers, row):
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    return SimpleUploadedFile("leads.xlsx", buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class CrmPhase3Tests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="p3-admin@test.local", password="pass12345", name="Admin", role=User.Role.ADMIN
        )
        self.manager = User.objects.create_user(
            email="p3-mgr@test.local", password="pass12345", name="Manager", role=User.Role.MANAGER
        )
        self.sales_a = User.objects.create_user(
            email="p3-sa@test.local", password="pass12345", name="Sales A", role=User.Role.SALES
        )
        self.sales_b = User.objects.create_user(
            email="p3-sb@test.local", password="pass12345", name="Sales B", role=User.Role.SALES
        )
        self.existing = Lead.objects.create(
            company_name="Keep Me",
            contact_person="Owner",
            mobile="9000000099",
            created_by=self.admin,
        )
        seed_crm()
        self.cats = {c.slug: c for c in BusinessCategory.objects.filter(slug__in=[s for s, _, _ in CATEGORIES])}

    def test_five_categories_exist_exactly_once(self):
        seed_crm()
        seed_crm()
        expected = {"scooter": "Scooter", "battery": "Battery", "cell": "Cells", "spare_parts": "Spare Parts", "counselling": "Counselling"}
        for slug, name in expected.items():
            qs = BusinessCategory.objects.filter(slug=slug)
            self.assertEqual(qs.count(), 1, slug)
            self.assertEqual(qs.get().name, name)

    def test_existing_leads_remain_intact(self):
        before = Lead.objects.get(pk=self.existing.pk)
        seed_crm()
        after = Lead.objects.get(pk=self.existing.pk)
        self.assertEqual(before.company_name, after.company_name)
        self.assertEqual(before.mobile, after.mobile)
        self.assertFalse(after.is_deleted)

    def test_each_category_returns_correct_schema(self):
        self.client.force_authenticate(self.admin)
        checks = {
            "scooter": "scooter_model",
            "battery": "battery_type",
            "cell": "cell_chemistry",
            "spare_parts": "part_name",
            "counselling": "student_name",
        }
        for slug, key in checks.items():
            res = self.client.get("/api/erp/leads/schema/", {"category": slug})
            self.assertEqual(res.status_code, 200, res.content)
            keys = [f["key"] for f in res.data["fields"]]
            self.assertIn(key, keys)
            self.assertEqual(res.data["category"]["name"], self.cats[slug].name)

    def test_category_specific_lead_creation(self):
        self.client.force_authenticate(self.admin)
        for i, (slug, extra) in enumerate(CATEGORY_PAYLOADS.items(), start=1):
            res = self.client.post(
                "/api/erp/leads/",
                {
                    "company_name": f"{slug} Co",
                    "contact_person": "Buyer",
                    "mobile": f"81000000{i:02d}",
                    "category": self.cats[slug].id,
                    "category_data": extra,
                },
                format="json",
            )
            self.assertEqual(res.status_code, 201, res.content)
            self.assertEqual(res.data["category_slug"], slug)
            for k, v in extra.items():
                self.assertEqual(res.data["category_data"].get(k), v)

    def test_category_specific_lead_editing(self):
        self.client.force_authenticate(self.admin)
        cat = self.cats["battery"]
        lead = Lead.objects.create(
            company_name="Batt Co",
            contact_person="B",
            mobile="9111111191",
            category=cat,
            category_data=CATEGORY_PAYLOADS["battery"],
            created_by=self.admin,
        )
        updated = dict(CATEGORY_PAYLOADS["battery"])
        updated["voltage"] = "72V"
        res = self.client.patch(f"/api/erp/leads/{lead.id}/", {"category_data": updated}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        lead.refresh_from_db()
        self.assertEqual(lead.category_data["voltage"], "72V")

    def test_category_filters(self):
        self.client.force_authenticate(self.admin)
        Lead.objects.create(
            company_name="Scoot",
            contact_person="S",
            mobile="9111111192",
            category=self.cats["scooter"],
            created_by=self.admin,
        )
        Lead.objects.create(
            company_name="Batt",
            contact_person="B",
            mobile="9111111193",
            category=self.cats["battery"],
            created_by=self.admin,
        )
        res = self.client.get("/api/erp/leads/", {"category_slug": "battery"})
        self.assertEqual(res.status_code, 200)
        slugs = {row["category_slug"] for row in res.data["results"]}
        self.assertEqual(slugs, {"battery"})

    def test_shared_sales_team_returns_executives(self):
        self.client.force_authenticate(self.admin)
        res = self.client.get("/api/auth/users/sales_team/")
        self.assertEqual(res.status_code, 200, res.content)
        ids = {row["id"] for row in res.data}
        self.assertIn(self.sales_a.id, ids)
        self.assertIn(self.sales_b.id, ids)
        self.assertIn(self.manager.id, ids)

    def test_any_executive_can_receive_any_category(self):
        self.client.force_authenticate(self.manager)
        for i, (slug, sales) in enumerate((("scooter", self.sales_b), ("counselling", self.sales_a), ("spare_parts", self.sales_b)), start=1):
            lead = Lead.objects.create(
                company_name=slug,
                contact_person="X",
                mobile=f"82000000{i:02d}",
                category=self.cats[slug],
                created_by=self.admin,
            )
            res = self.client.post(
                "/api/erp/leads/bulk_assign/",
                {"lead_ids": [lead.id], "assigned_to": sales.id},
                format="json",
            )
            self.assertEqual(res.status_code, 200, res.content)
            lead.refresh_from_db()
            self.assertEqual(lead.assigned_to_id, sales.id)

    def test_bulk_assignment_with_category_filter(self):
        self.client.force_authenticate(self.admin)
        a = Lead.objects.create(
            company_name="A", contact_person="A", mobile="9333333301", category=self.cats["cell"], created_by=self.admin
        )
        b = Lead.objects.create(
            company_name="B", contact_person="B", mobile="9333333302", category=self.cats["cell"], created_by=self.admin
        )
        other = Lead.objects.create(
            company_name="C", contact_person="C", mobile="9333333303", category=self.cats["scooter"], created_by=self.admin
        )
        listed = self.client.get("/api/erp/leads/", {"unassigned": "1", "category_slug": "cell"})
        ids = [row["id"] for row in listed.data["results"]]
        self.assertIn(a.id, ids)
        self.assertIn(b.id, ids)
        self.assertNotIn(other.id, ids)
        res = self.client.post("/api/erp/leads/bulk_assign/", {"lead_ids": ids, "assigned_to": self.sales_a.id}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["assigned"], 2)
        other.refresh_from_db()
        self.assertIsNone(other.assigned_to_id)

    def test_assignment_history_records_category_and_source(self):
        self.client.force_authenticate(self.admin)
        lead = Lead.objects.create(
            company_name="Hist",
            contact_person="H",
            mobile="9444444401",
            category=self.cats["spare_parts"],
            created_by=self.admin,
        )
        self.client.post("/api/erp/leads/bulk_assign/", {"lead_ids": [lead.id], "assigned_to": self.sales_a.id}, format="json")
        log = self.client.get("/api/erp/leads/assignment_log/", {"category_slug": "spare_parts"})
        self.assertEqual(log.status_code, 200, log.content)
        recent = log.data["recent"]
        self.assertTrue(any(r["lead_id"] == lead.id and r["source"] == LeadAssignment.Source.BULK for r in recent))
        self.assertTrue(any(r["category"] == "Spare Parts" for r in recent if r["lead_id"] == lead.id))
        self.assertIsInstance(log.data["unassigned_by_category"], list)
        self.assertIsInstance(log.data["today_by_category"], list)

    def test_excel_template_generation(self):
        self.client.force_authenticate(self.admin)
        missing = self.client.get("/api/erp/leads/import_template/")
        self.assertEqual(missing.status_code, 400)
        for slug in CATEGORY_PAYLOADS:
            res = self.client.get("/api/erp/leads/import_template/", {"category": slug})
            self.assertEqual(res.status_code, 200, slug)
            wb = load_workbook(BytesIO(res.content))
            headers = [cell.value for cell in next(wb.active.iter_rows(max_row=1))]
            required_label = CATEGORY_SCHEMAS[slug][0]["label"]
            self.assertIn(required_label, headers)

    def test_excel_import_mapping(self):
        self.client.force_authenticate(self.admin)
        cat = self.cats["spare_parts"]
        headers = ["Company / Customer Name", "Contact Person", "Mobile Number", "Part Name", "Part Category", "Part Number", "Required Quantity", "Vehicle Compatibility", "Budget"]
        upload = _xlsx(headers, ["Parts Co", "Ravi", "9555555501", "Controller", "Electrical", "SP-01", "10", "S1", "25000"])
        res = self.client.post(
            "/api/erp/leads/import_preview/",
            {"file": upload, "category": str(cat.id), "source": "direct"},
            format="multipart",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data["batch"]["success_count"], 1)
        payload = res.data["rows"][0]["payload"]
        self.assertEqual(payload.get("part_name"), "Controller")
        self.assertEqual(payload.get("part_number"), "SP-01")
        confirm = self.client.post(
            "/api/erp/leads/import_confirm/",
            {"batch_id": res.data["batch"]["id"], "assigned_to": self.sales_a.id},
            format="json",
        )
        self.assertEqual(confirm.status_code, 200, confirm.content)
        lead = Lead.objects.get(mobile="9555555501", category=cat)
        self.assertEqual(lead.category_data.get("part_name"), "Controller")
        hist = LeadAssignment.objects.get(lead=lead)
        self.assertEqual(hist.source, LeadAssignment.Source.IMPORT)
        self.assertEqual(hist.assigned_to_id, self.sales_a.id)

    def test_duplicate_detection_mobile_and_category(self):
        self.client.force_authenticate(self.admin)
        Lead.objects.create(
            company_name="Dup Scooter",
            contact_person="D",
            mobile="9666666601",
            category=self.cats["scooter"],
            created_by=self.admin,
        )
        headers = ["Company / Customer Name", "Contact Person", "Mobile Number", "Scooter Model", "Quantity", "Investment Budget", "Showroom Availability"]
        scooter_file = _xlsx(headers, ["Dup Scooter", "D", "9666666601", "S1", "1", "2L", "Yes"])
        dup = self.client.post(
            "/api/erp/leads/import_preview/",
            {"file": scooter_file, "category": str(self.cats["scooter"].id), "source": "direct"},
            format="multipart",
        )
        self.assertEqual(dup.status_code, 200, dup.content)
        self.assertEqual(dup.data["batch"]["duplicate_count"], 1)
        batt_headers = ["Company / Customer Name", "Contact Person", "Mobile Number", "Battery Type", "Voltage", "Capacity (Ah)", "Application", "OEM Requirement"]
        batt_file = _xlsx(batt_headers, ["Dup Battery", "D", "9666666601", "Lithium", "48V", "30", "EV", "Yes"])
        other = self.client.post(
            "/api/erp/leads/import_preview/",
            {"file": batt_file, "category": str(self.cats["battery"].id), "source": "direct"},
            format="multipart",
        )
        self.assertEqual(other.status_code, 200, other.content)
        self.assertEqual(other.data["batch"]["duplicate_count"], 0)
        self.assertEqual(other.data["batch"]["success_count"], 1)
        no_cat = self.client.post(
            "/api/erp/leads/import_preview/",
            {"file": _xlsx(batt_headers, ["Dup Battery", "D", "9666666601", "Lithium", "48V", "30", "EV", "Yes"]), "source": "direct"},
            format="multipart",
        )
        self.assertEqual(no_cat.status_code, 400)

    def test_product_wise_reports(self):
        self.client.force_authenticate(self.admin)
        Lead.objects.create(
            company_name="Won Scoot",
            contact_person="W",
            mobile="9777777701",
            category=self.cats["scooter"],
            status=Lead.Status.WON,
            created_by=self.admin,
        )
        Lead.objects.create(
            company_name="New Batt",
            contact_person="N",
            mobile="9777777702",
            category=self.cats["battery"],
            status=Lead.Status.NEW,
            created_by=self.admin,
        )
        res = self.client.get("/api/erp/leads/dashboard/")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertGreaterEqual(res.data["total"], 3)
        by_slug = {row["slug"]: row for row in res.data["category_kpis"]}
        self.assertEqual(by_slug["scooter"]["won"], 1)
        self.assertGreaterEqual(by_slug["battery"]["new"], 1)
        self.assertIn("conversion_rate", res.data)

    def test_employee_category_performance(self):
        self.client.force_authenticate(self.admin)
        Lead.objects.create(
            company_name="A Scoot",
            contact_person="A",
            mobile="9888888801",
            category=self.cats["scooter"],
            assigned_to=self.sales_a,
            status=Lead.Status.WON,
            expected_budget="10000",
            created_by=self.admin,
        )
        Lead.objects.create(
            company_name="A Cell",
            contact_person="A",
            mobile="9888888802",
            category=self.cats["cell"],
            assigned_to=self.sales_a,
            created_by=self.admin,
        )
        res = self.client.get("/api/erp/sales-teams/performance/")
        self.assertEqual(res.status_code, 200, res.content)
        row = next(r for r in res.data["results"] if r["employee_id_pk"] == self.sales_a.id)
        self.assertEqual(row["by_category"]["scooter"]["assigned"], 1)
        self.assertEqual(row["by_category"]["scooter"]["won"], 1)
        self.assertEqual(row["by_category"]["cell"]["assigned"], 1)
        self.assertEqual(row["expected_budget_total"], 10000.0)
        self.assertTrue(row["revenue_is_actual"])
        self.assertIn("Actual Sales", row["revenue_label"])
