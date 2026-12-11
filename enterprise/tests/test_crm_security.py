from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from enterprise.models import Lead, LeadCall, LeadFollowUp


class CrmSecurityTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="admin-sec@test.local", password="pass12345", name="Admin", role=User.Role.ADMIN
        )
        self.manager = User.objects.create_user(
            email="mgr-sec@test.local", password="pass12345", name="Manager", role=User.Role.MANAGER
        )
        self.sales_a = User.objects.create_user(
            email="sales-a@test.local", password="pass12345", name="Sales A", role=User.Role.SALES
        )
        self.sales_b = User.objects.create_user(
            email="sales-b@test.local", password="pass12345", name="Sales B", role=User.Role.SALES
        )
        self.hr = User.objects.create_user(
            email="hr-sec@test.local", password="pass12345", name="HR", role=User.Role.HR
        )
        self.accountant = User.objects.create_user(
            email="acc-sec@test.local", password="pass12345", name="Accounts", role=User.Role.ACCOUNTANT
        )
        self.md = User.objects.create_user(
            email="md-sec@test.local", password="pass12345", name="MD", role=User.Role.MD
        )
        self.lead_a = Lead.objects.create(
            company_name="Lead A Co",
            contact_person="A",
            mobile="9000000001",
            assigned_to=self.sales_a,
            created_by=self.admin,
        )
        self.lead_b = Lead.objects.create(
            company_name="Lead B Co",
            contact_person="B",
            mobile="9000000002",
            assigned_to=self.sales_b,
            created_by=self.admin,
        )

    def _call_payload(self, lead_id):
        return {
            "lead": lead_id,
            "called_at": timezone.now().isoformat(),
            "call_type": "outgoing",
            "outcome": "connected",
            "notes": "test call",
        }

    def _follow_payload(self, lead_id):
        return {
            "lead": lead_id,
            "due_at": timezone.now().isoformat(),
            "notes": "test follow",
        }

    def test_sales_cannot_log_call_on_other_lead(self):
        self.client.force_authenticate(self.sales_a)
        res = self.client.post("/api/erp/lead-calls/", self._call_payload(self.lead_b.id), format="json")
        self.assertEqual(res.status_code, 403, res.content)

    def test_sales_can_log_call_on_own_lead(self):
        self.client.force_authenticate(self.sales_a)
        res = self.client.post("/api/erp/lead-calls/", self._call_payload(self.lead_a.id), format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(LeadCall.objects.filter(lead=self.lead_a, employee=self.sales_a).count(), 1)

    def test_hr_cannot_log_call(self):
        self.client.force_authenticate(self.hr)
        res = self.client.post("/api/erp/lead-calls/", self._call_payload(self.lead_a.id), format="json")
        self.assertEqual(res.status_code, 403, res.content)

    def test_accountant_cannot_log_call(self):
        self.client.force_authenticate(self.accountant)
        res = self.client.post("/api/erp/lead-calls/", self._call_payload(self.lead_a.id), format="json")
        self.assertEqual(res.status_code, 403, res.content)

    def test_md_cannot_log_call_write_policy(self):
        self.client.force_authenticate(self.md)
        res = self.client.post("/api/erp/lead-calls/", self._call_payload(self.lead_a.id), format="json")
        self.assertEqual(res.status_code, 403, res.content)

    def test_sales_cannot_create_followup_on_other_lead(self):
        self.client.force_authenticate(self.sales_a)
        res = self.client.post("/api/erp/followups/", self._follow_payload(self.lead_b.id), format="json")
        self.assertEqual(res.status_code, 403, res.content)

    def test_sales_can_create_followup_on_own_lead(self):
        self.client.force_authenticate(self.sales_a)
        res = self.client.post("/api/erp/followups/", self._follow_payload(self.lead_a.id), format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(LeadFollowUp.objects.filter(lead=self.lead_a).count(), 1)

    def test_hr_cannot_create_followup(self):
        self.client.force_authenticate(self.hr)
        res = self.client.post("/api/erp/followups/", self._follow_payload(self.lead_a.id), format="json")
        self.assertEqual(res.status_code, 403, res.content)

    def test_sales_cannot_patch_assigned_to(self):
        self.client.force_authenticate(self.sales_a)
        res = self.client.patch(
            f"/api/erp/leads/{self.lead_a.id}/",
            {"assigned_to": self.sales_b.id},
            format="json",
        )
        self.assertEqual(res.status_code, 403, res.content)
        self.lead_a.refresh_from_db()
        self.assertEqual(self.lead_a.assigned_to_id, self.sales_a.id)

    def test_sales_can_patch_own_lead_status(self):
        self.client.force_authenticate(self.sales_a)
        res = self.client.patch(
            f"/api/erp/leads/{self.lead_a.id}/",
            {"status": "contacted"},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.lead_a.refresh_from_db()
        self.assertEqual(self.lead_a.status, "contacted")

    def test_admin_can_reassign(self):
        self.client.force_authenticate(self.admin)
        res = self.client.patch(
            f"/api/erp/leads/{self.lead_a.id}/",
            {"assigned_to": self.sales_b.id},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.lead_a.refresh_from_db()
        self.assertEqual(self.lead_a.assigned_to_id, self.sales_b.id)

    def test_manager_can_bulk_assign(self):
        self.client.force_authenticate(self.manager)
        res = self.client.post(
            "/api/erp/leads/bulk_assign/",
            {"lead_ids": [self.lead_a.id], "assigned_to": self.sales_b.id},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data.get("assigned"), 1)
        self.lead_a.refresh_from_db()
        self.assertEqual(self.lead_a.assigned_to_id, self.sales_b.id)

    def test_sales_cannot_bulk_assign(self):
        self.client.force_authenticate(self.sales_a)
        res = self.client.post(
            "/api/erp/leads/bulk_assign/",
            {"lead_ids": [self.lead_b.id], "assigned_to": self.sales_a.id},
            format="json",
        )
        self.assertEqual(res.status_code, 403, res.content)

    def test_sales_cannot_retrieve_other_lead(self):
        self.client.force_authenticate(self.sales_a)
        res = self.client.get(f"/api/erp/leads/{self.lead_b.id}/")
        self.assertEqual(res.status_code, 404, res.content)

    def test_admin_can_retrieve_any_lead(self):
        self.client.force_authenticate(self.admin)
        res = self.client.get(f"/api/erp/leads/{self.lead_b.id}/")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data["id"], self.lead_b.id)
