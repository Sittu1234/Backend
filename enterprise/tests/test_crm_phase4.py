from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from customers.models import Customer
from enterprise.crm_schema import seed_crm
from enterprise.kpi import achievement_pct
from enterprise.models import (
    BusinessCategory,
    Lead,
    LeadAssignment,
    LeadCall,
    LeadConversion,
    LeadFollowUp,
    Payment,
    SalesTarget,
)
from invoices.models import ProformaInvoice


class CrmPhase4Tests(APITestCase):
    def setUp(self):
        seed_crm()
        self.admin = User.objects.create_user(
            email="p4-admin@test.local", password="pass12345", name="Admin", role=User.Role.ADMIN
        )
        self.sales_a = User.objects.create_user(
            email="p4-sa@test.local", password="pass12345", name="Sales A", role=User.Role.SALES
        )
        self.sales_b = User.objects.create_user(
            email="p4-sb@test.local", password="pass12345", name="Sales B", role=User.Role.SALES
        )
        self.cat = BusinessCategory.objects.get(slug="scooter")

    def _row(self, emp, **params):
        self.client.force_authenticate(self.admin)
        res = self.client.get("/api/erp/sales-teams/performance/", params)
        self.assertEqual(res.status_code, 200, res.content)
        return next(r for r in res.data["results"] if r["employee_id_pk"] == emp.id), res.data

    def test_zero_target_is_na_not_100(self):
        self.assertIsNone(achievement_pct(5, 0))
        self.assertIsNone(achievement_pct(0, None))
        self.assertEqual(achievement_pct(5, 10), 50.0)
        row, _ = self._row(self.sales_a)
        self.assertIsNone(row["target_achievement"])
        self.assertIsNone(row["lead_achievement"])

    def test_connected_only_from_connected_outcome(self):
        lead = Lead.objects.create(
            company_name="Call Co", contact_person="C", mobile="9114000001", assigned_to=self.sales_a, created_by=self.admin
        )
        now = timezone.now()
        LeadCall.objects.create(lead=lead, employee=self.sales_a, called_at=now, outcome=LeadCall.Outcome.CONNECTED, duration_seconds=60)
        LeadCall.objects.create(lead=lead, employee=self.sales_a, called_at=now, outcome=LeadCall.Outcome.INTERESTED, duration_seconds=None)
        LeadCall.objects.create(lead=lead, employee=self.sales_a, called_at=now, outcome=LeadCall.Outcome.CALLBACK)
        LeadCall.objects.create(lead=lead, employee=self.sales_a, called_at=now, outcome=LeadCall.Outcome.BUSY)
        row, _ = self._row(self.sales_a)
        self.assertEqual(row["total_calls"], 4)
        self.assertEqual(row["connected_calls"], 1)
        self.assertEqual(row["interested_calls"], 1)
        self.assertEqual(row["callback_calls"], 1)
        self.assertEqual(row["busy_calls"], 1)
        self.assertEqual(row["call_duration_seconds"], 60)
        self.assertEqual(row["avg_duration_seconds"], 60)

    def test_assigned_uses_assignment_history_not_created_at(self):
        old = timezone.now() - timedelta(days=40)
        lead = Lead.objects.create(
            company_name="Hist", contact_person="H", mobile="9114000002", assigned_to=self.sales_a, created_by=self.admin
        )
        Lead.objects.filter(pk=lead.pk).update(created_at=old)
        LeadAssignment.objects.create(lead=lead, assigned_to=self.sales_a, assigned_by=self.admin, source="manual")
        today = timezone.localdate().isoformat()
        row, _ = self._row(self.sales_a, date_from=today, date_to=today)
        self.assertEqual(row["assigned"], 1)
        row_old, _ = self._row(self.sales_a, date_from="2020-01-01", date_to="2020-01-02")
        self.assertEqual(row_old["assigned"], 0)

    def test_actual_revenue_from_invoiced_not_expected_budget(self):
        lead = Lead.objects.create(
            company_name="Deal Co",
            contact_person="D",
            mobile="9114000003",
            assigned_to=self.sales_a,
            status=Lead.Status.WON,
            expected_budget="999999",
            created_by=self.admin,
            category=self.cat,
        )
        dealer = Customer.objects.create(
            customer_name="D",
            company_name="Deal Co",
            mobile="9114000003",
            billing_address="x",
            state="UP",
            city="Noida",
            pincode="201301",
            assigned_to=self.sales_a,
        )
        lead.converted_dealer = dealer
        lead.save(update_fields=["converted_dealer"])
        LeadConversion.objects.create(lead=lead, kind=LeadConversion.Kind.DEALER, dealer=dealer, converted_by=self.sales_a)
        today = timezone.localdate()
        ProformaInvoice.objects.create(
            pi_number="PI-TEST-1",
            customer=dealer,
            status=ProformaInvoice.Status.INVOICED,
            tax_invoice_number="INV-TEST-1",
            tax_invoice_date=today,
            subtotal=Decimal("10000"),
            gst_amount=Decimal("1800"),
            grand_total=Decimal("11800"),
            created_by=self.admin,
        )
        ProformaInvoice.objects.create(
            pi_number="PI-TEST-DRAFT",
            customer=dealer,
            status=ProformaInvoice.Status.DRAFT,
            subtotal=Decimal("50000"),
            gst_amount=Decimal("9000"),
            grand_total=Decimal("59000"),
        )
        row, data = self._row(self.sales_a)
        self.assertEqual(row["actual_revenue"], 10000.0)
        self.assertEqual(row["revenue"], 10000.0)
        self.assertTrue(row["revenue_is_actual"])
        self.assertEqual(row["expected_budget_total"], 999999.0)
        self.assertNotEqual(row["revenue"], row["expected_budget_total"])

        other = Customer.objects.create(
            customer_name="No lead",
            company_name="Orphan",
            mobile="9114000099",
            billing_address="y",
            state="UP",
            city="Noida",
            pincode="201301",
        )
        ProformaInvoice.objects.create(
            pi_number="PI-TEST-ORPHAN",
            customer=other,
            status=ProformaInvoice.Status.INVOICED,
            tax_invoice_number="INV-TEST-ORPHAN",
            tax_invoice_date=today,
            subtotal=Decimal("2000"),
            gst_amount=Decimal("360"),
            grand_total=Decimal("2360"),
        )
        _, data = self._row(self.sales_a)
        self.assertEqual(data["totals"]["unattributed_sales"], 2000.0)

    def test_reassignment_does_not_move_historical_revenue(self):
        lead = Lead.objects.create(
            company_name="Keep", contact_person="K", mobile="9114000004", assigned_to=self.sales_a, created_by=self.admin, category=self.cat
        )
        dealer = Customer.objects.create(
            customer_name="K", company_name="Keep", mobile="9114000004", billing_address="x", state="UP", city="Noida", pincode="201301"
        )
        LeadConversion.objects.create(lead=lead, kind=LeadConversion.Kind.DEALER, dealer=dealer, converted_by=self.sales_a)
        lead.assigned_to = self.sales_b
        lead.converted_dealer = dealer
        lead.status = Lead.Status.WON
        lead.save()
        ProformaInvoice.objects.create(
            pi_number="PI-TEST-2",
            customer=dealer,
            status=ProformaInvoice.Status.INVOICED,
            tax_invoice_number="INV-TEST-2",
            tax_invoice_date=timezone.localdate(),
            subtotal=Decimal("4000"),
            gst_amount=Decimal("720"),
            grand_total=Decimal("4720"),
        )
        a, _ = self._row(self.sales_a)
        b, _ = self._row(self.sales_b)
        self.assertEqual(a["actual_revenue"], 4000.0)
        self.assertEqual(b["actual_revenue"], 0.0)

    def test_collections_from_payment_records(self):
        dealer = Customer.objects.create(
            customer_name="Pay", company_name="Pay Co", mobile="9114000005", billing_address="x", state="UP", city="Noida", pincode="201301"
        )
        lead = Lead.objects.create(
            company_name="Pay Co", contact_person="P", mobile="9114000005", assigned_to=self.sales_a, created_by=self.admin
        )
        LeadConversion.objects.create(lead=lead, kind=LeadConversion.Kind.DEALER, dealer=dealer, converted_by=self.sales_a)
        inv = ProformaInvoice.objects.create(
            pi_number="PI-TEST-3",
            customer=dealer,
            status=ProformaInvoice.Status.INVOICED,
            tax_invoice_number="INV-TEST-3",
            tax_invoice_date=timezone.localdate(),
            subtotal=Decimal("5000"),
            gst_amount=Decimal("900"),
            grand_total=Decimal("5900"),
            advance_received=Decimal("1000"),
        )
        Payment.objects.create(customer=dealer, invoice=inv, amount=Decimal("1000"), received_on=timezone.localdate(), received_by=self.sales_a)
        row, _ = self._row(self.sales_a)
        self.assertEqual(row["collections"], 1000.0)
        self.assertEqual(row["outstanding"], 4900.0)

    def test_duplicate_monthly_target_rejected(self):
        self.client.force_authenticate(self.admin)
        month = timezone.localdate().replace(day=1).isoformat()
        payload = {"employee": self.sales_a.id, "month": month, "lead_target": 20, "call_target": 100, "revenue_target": 50000}
        first = self.client.post("/api/erp/sales-targets/", payload, format="json")
        self.assertEqual(first.status_code, 201, first.content)
        dup = self.client.post("/api/erp/sales-targets/", payload, format="json")
        self.assertEqual(dup.status_code, 400)
        later = timezone.localdate().replace(day=1)
        if later.month == 12:
            later = later.replace(year=later.year + 1, month=1)
        else:
            later = later.replace(month=later.month + 1)
        nxt = self.client.post(
            "/api/erp/sales-targets/",
            {**payload, "month": later.isoformat(), "lead_target": 30},
            format="json",
        )
        self.assertEqual(nxt.status_code, 201, nxt.content)
        self.assertEqual(SalesTarget.objects.filter(employee=self.sales_a).count(), 2)

    def test_target_achievement_uses_actuals(self):
        month = timezone.localdate().replace(day=1)
        SalesTarget.objects.create(employee=self.sales_a, month=month, lead_target=10, call_target=10, followup_target=4, revenue_target=Decimal("20000"))
        Lead.objects.create(company_name="L1", contact_person="A", mobile="9114000006", assigned_to=self.sales_a, created_by=self.admin)
        lead = Lead.objects.create(company_name="L2", contact_person="A", mobile="9114000007", assigned_to=self.sales_a, created_by=self.admin)
        LeadCall.objects.create(lead=lead, employee=self.sales_a, called_at=timezone.now(), outcome=LeadCall.Outcome.CONNECTED)
        LeadFollowUp.objects.create(lead=lead, assigned_to=self.sales_a, due_at=timezone.now(), is_done=True, completed_at=timezone.now())
        row, _ = self._row(self.sales_a)
        self.assertEqual(row["lead_achievement"], 20.0)
        self.assertEqual(row["call_achievement"], 10.0)
        self.assertEqual(row["followup_achievement"], 25.0)
        self.assertEqual(row["revenue_achievement"], 0.0)
        self.assertIsNotNone(row["target_achievement"])
        self.assertIn("leads", row["combined_formula"])

    def test_sales_sees_only_own_performance(self):
        Lead.objects.create(company_name="A", contact_person="A", mobile="9114000008", assigned_to=self.sales_a, created_by=self.admin)
        Lead.objects.create(company_name="B", contact_person="B", mobile="9114000009", assigned_to=self.sales_b, created_by=self.admin)
        self.client.force_authenticate(self.sales_a)
        res = self.client.get("/api/erp/sales-teams/performance/")
        self.assertEqual(res.status_code, 200)
        ids = {r["employee_id_pk"] for r in res.data["results"]}
        self.assertEqual(ids, {self.sales_a.id})

    def test_followup_complete_counted_once(self):
        lead = Lead.objects.create(company_name="FU", contact_person="F", mobile="9114000010", assigned_to=self.sales_a, created_by=self.admin)
        fu = LeadFollowUp.objects.create(lead=lead, assigned_to=self.sales_a, due_at=timezone.now(), created_by=self.admin)
        self.client.force_authenticate(self.admin)
        self.client.post(f"/api/erp/followups/{fu.id}/complete/", {"outcome": "done"}, format="json")
        self.client.post(f"/api/erp/followups/{fu.id}/complete/", {"outcome": "done again"}, format="json")
        row, _ = self._row(self.sales_a)
        self.assertEqual(row["completed_followups"], 1)

    def test_category_kpis_on_shared_team(self):
        batt = BusinessCategory.objects.get(slug="battery")
        Lead.objects.create(
            company_name="Scoot", contact_person="S", mobile="9114000011", assigned_to=self.sales_a, category=self.cat, created_by=self.admin
        )
        Lead.objects.create(
            company_name="Batt", contact_person="B", mobile="9114000012", assigned_to=self.sales_a, category=batt, created_by=self.admin
        )
        row, _ = self._row(self.sales_a)
        self.assertEqual(row["by_category"]["scooter"]["assigned"], 1)
        self.assertEqual(row["by_category"]["battery"]["assigned"], 1)

    def test_kpi_weights_admin_only(self):
        self.client.force_authenticate(self.sales_a)
        denied = self.client.put("/api/erp/sales-targets/kpi_weights/", {"leads": 40, "calls": 20, "followups": 20, "revenue": 20}, format="json")
        self.assertEqual(denied.status_code, 403)
        self.client.force_authenticate(self.admin)
        ok = self.client.put("/api/erp/sales-targets/kpi_weights/", {"leads": 40, "calls": 20, "followups": 20, "revenue": 20}, format="json")
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(ok.data["leads"], 40)
