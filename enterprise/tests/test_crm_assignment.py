from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from enterprise.models import Lead, LeadAssignment, LeadAssignmentRule
from enterprise.performance_views import assigned_count_for


class FakeRequest:
    def __init__(self, date_from="", date_to="", category_slug=""):
        self.query_params = {"date_from": date_from, "date_to": date_to, "category_slug": category_slug}


class CrmAssignmentTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="asg-admin@test.local", password="pass12345", name="Admin", role=User.Role.ADMIN
        )
        self.manager = User.objects.create_user(
            email="asg-mgr@test.local", password="pass12345", name="Manager", role=User.Role.MANAGER
        )
        self.sales_a = User.objects.create_user(
            email="asg-sa@test.local", password="pass12345", name="Sales A", role=User.Role.SALES
        )
        self.sales_b = User.objects.create_user(
            email="asg-sb@test.local", password="pass12345", name="Sales B", role=User.Role.SALES
        )

    def test_manual_self_assignment_on_create(self):
        self.client.force_authenticate(self.sales_a)
        res = self.client.post(
            "/api/erp/leads/",
            {
                "company_name": "Self Co",
                "contact_person": "Owner",
                "mobile": "9111111111",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        lead = Lead.objects.get(pk=res.data["id"])
        self.assertEqual(lead.assigned_to_id, self.sales_a.id)
        self.assertIsNotNone(lead.assigned_at)
        hist = LeadAssignment.objects.filter(lead=lead)
        self.assertEqual(hist.count(), 1)
        row = hist.get()
        self.assertEqual(row.source, LeadAssignment.Source.SELF)
        self.assertEqual(row.assigned_to_id, self.sales_a.id)
        self.assertIsNone(row.previous_user_id)

    def test_bulk_assignment_writes_history(self):
        lead = Lead.objects.create(company_name="U", contact_person="U", mobile="9222222222", created_by=self.admin)
        self.client.force_authenticate(self.manager)
        res = self.client.post(
            "/api/erp/leads/bulk_assign/",
            {"lead_ids": [lead.id], "assigned_to": self.sales_a.id},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data["assigned"], 1)
        lead.refresh_from_db()
        self.assertEqual(lead.assigned_to_id, self.sales_a.id)
        self.assertIsNotNone(lead.assigned_at)
        row = LeadAssignment.objects.get(lead=lead)
        self.assertEqual(row.source, LeadAssignment.Source.BULK)
        self.assertEqual(row.assigned_by_id, self.manager.id)

    def test_duplicate_bulk_same_assignee_is_noop(self):
        lead = Lead.objects.create(
            company_name="D", contact_person="D", mobile="9333333333", assigned_to=self.sales_a, created_by=self.admin
        )
        LeadAssignment.objects.create(lead=lead, assigned_to=self.sales_a, assigned_by=self.admin, source="bulk")
        self.client.force_authenticate(self.admin)
        res = self.client.post(
            "/api/erp/leads/bulk_assign/",
            {"lead_ids": [lead.id], "assigned_to": self.sales_a.id},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data["assigned"], 0)
        self.assertEqual(LeadAssignment.objects.filter(lead=lead).count(), 1)

    def test_reassignment_stores_previous(self):
        lead = Lead.objects.create(
            company_name="R", contact_person="R", mobile="9444444444", assigned_to=self.sales_a, created_by=self.admin
        )
        self.client.force_authenticate(self.admin)
        res = self.client.patch(f"/api/erp/leads/{lead.id}/", {"assigned_to": self.sales_b.id}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        row = LeadAssignment.objects.filter(lead=lead).order_by("-id").first()
        self.assertEqual(row.previous_user_id, self.sales_a.id)
        self.assertEqual(row.assigned_to_id, self.sales_b.id)
        self.assertEqual(row.source, LeadAssignment.Source.MANUAL)
        self.assertEqual(row.assigned_by_id, self.admin.id)

    def test_auto_rule_assignment(self):
        LeadAssignmentRule.objects.create(
            name="City rule",
            city="Lucknow",
            assigned_to=self.sales_b,
            is_active=True,
        )
        self.client.force_authenticate(self.admin)
        res = self.client.post(
            "/api/erp/leads/",
            {
                "company_name": "Rule Co",
                "contact_person": "R",
                "mobile": "9555555555",
                "city": "Lucknow",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        lead = Lead.objects.get(pk=res.data["id"])
        self.assertEqual(lead.assigned_to_id, self.sales_b.id)
        row = LeadAssignment.objects.get(lead=lead)
        self.assertEqual(row.source, LeadAssignment.Source.AUTO_RULE)

    def test_json_bulk_import_assignment(self):
        self.client.force_authenticate(self.admin)
        res = self.client.post(
            "/api/erp/leads/bulk/",
            {
                "assigned_to": self.sales_a.id,
                "leads": [
                    {"company_name": "Imp Co", "contact_person": "I", "mobile": "9666666666"},
                ],
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data["created"], 1)
        lead = Lead.objects.get(pk=res.data["leads"][0]["id"])
        self.assertEqual(lead.assigned_to_id, self.sales_a.id)
        row = LeadAssignment.objects.get(lead=lead)
        self.assertEqual(row.source, LeadAssignment.Source.IMPORT)

    def test_assignment_log_date_and_employee_filter(self):
        lead = Lead.objects.create(company_name="L", contact_person="L", mobile="9777777777", created_by=self.admin)
        self.client.force_authenticate(self.manager)
        self.client.post("/api/erp/leads/bulk_assign/", {"lead_ids": [lead.id], "assigned_to": self.sales_a.id}, format="json")
        today = timezone.localdate().isoformat()
        res = self.client.get(f"/api/erp/leads/assignment_log/?date_from={today}&date_to={today}&assigned_to={self.sales_a.id}")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertGreaterEqual(res.data["today_total"], 1)
        self.assertTrue(any(r["assigned_to_id"] == self.sales_a.id for r in res.data["recent"]))
        self.assertTrue(any(r["count"] >= 1 for r in res.data["by_person"]))

    def test_assigned_count_uses_assignment_date_not_created_at(self):
        old = timezone.now() - timedelta(days=40)
        lead = Lead.objects.create(
            company_name="Old",
            contact_person="O",
            mobile="9888888888",
            assigned_to=self.sales_a,
            created_by=self.admin,
        )
        Lead.objects.filter(pk=lead.pk).update(created_at=old)
        LeadAssignment.objects.create(
            lead=lead,
            assigned_to=self.sales_a,
            assigned_by=self.admin,
            source="manual",
        )
        today = timezone.localdate().isoformat()
        req = FakeRequest(date_from=today, date_to=today)
        current = Lead.objects.filter(assigned_to=self.sales_a)
        self.assertEqual(assigned_count_for(self.sales_a, req, current), 1)
        req_old = FakeRequest(date_from="2020-01-01", date_to="2020-01-02")
        self.assertEqual(assigned_count_for(self.sales_a, req_old, current), 0)

    def test_assignment_user_date_returns_those_leads(self):
        lead = Lead.objects.create(company_name="Drill", contact_person="D", mobile="9666666666", created_by=self.admin)
        self.client.force_authenticate(self.manager)
        self.client.post("/api/erp/leads/bulk_assign/", {"lead_ids": [lead.id], "assigned_to": self.sales_a.id}, format="json")
        today = timezone.localdate().isoformat()
        res = self.client.get(
            "/api/erp/leads/",
            {"assignment_user": self.sales_a.id, "assigned_from": today, "assigned_to_date": today},
        )
        self.assertEqual(res.status_code, 200, res.content)
        ids = [row["id"] for row in res.data["results"]]
        self.assertIn(lead.id, ids)
