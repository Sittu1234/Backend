from datetime import time, timedelta
from decimal import Decimal

from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.test import APITestCase

from accounts.models import User
from attendance.models import Attendance
from company.models import CompanyEvent
from customers.models import Customer
from enterprise.models import (
    Department,
    EmployeeProfile,
    Lead,
    LeadAssignment,
    LeadCall,
    LeadConversion,
    LeadFollowUp,
    LeaveRequest,
    Notification,
    Payment,
)
from enterprise.notify import notify
from invoices.models import ProformaInvoice


class CrmPhase5Tests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="p5-admin@test.local", password="pass12345", name="Admin", role=User.Role.ADMIN
        )
        self.md = User.objects.create_user(
            email="p5-md@test.local", password="pass12345", name="MD", role=User.Role.MD
        )
        self.manager = User.objects.create_user(
            email="p5-mgr@test.local", password="pass12345", name="Manager", role=User.Role.MANAGER
        )
        self.sales_a = User.objects.create_user(
            email="p5-sa@test.local", password="pass12345", name="Sales A", role=User.Role.SALES
        )
        self.sales_b = User.objects.create_user(
            email="p5-sb@test.local", password="pass12345", name="Sales B", role=User.Role.SALES
        )
        self.counselling = User.objects.create_user(
            email="p5-co@test.local", password="pass12345", name="Counsel", role=User.Role.COUNSELLING
        )
        self.hr = User.objects.create_user(
            email="p5-hr@test.local", password="pass12345", name="HR", role=User.Role.HR
        )
        self.tech = User.objects.create_user(
            email="p5-tech@test.local", password="pass12345", name="Tech", role=User.Role.TECHNICIAN
        )
        self.dealer = User.objects.create_user(
            email="p5-dl@test.local", password="pass12345", name="Dealer", role=User.Role.DEALER
        )
        self.dept = Department.objects.create(name="Sales North", code="SN")
        EmployeeProfile.objects.create(user=self.sales_a, department=self.dept)
        self.today = timezone.localdate()
        self.yesterday = self.today - timedelta(days=1)
        Attendance.objects.create(
            user=self.sales_a,
            date=self.today,
            check_in=time(9, 10),
            check_out=time(18, 0),
            status=Attendance.Status.PRESENT,
            is_late=True,
            late_minutes=10,
            working_minutes=530,
        )

    def _get(self, user, **params):
        self.client.force_authenticate(user)
        res = self.client.get("/api/attendance/daily_productivity/", params)
        self.assertEqual(res.status_code, 200, res.content)
        return res.data

    def _rows_for(self, data, emp, day=None):
        day = (day or self.today).isoformat()
        return [r for r in data["rows"] if r["employee_id_pk"] == emp.id and r["date"] == day]

    def test_daily_productivity_api_response(self):
        lead = Lead.objects.create(
            company_name="P5 Co", contact_person="P", mobile="9115000001", assigned_to=self.sales_a, created_by=self.admin
        )
        LeadAssignment.objects.create(lead=lead, assigned_to=self.sales_a, assigned_by=self.admin, source="manual")
        LeadCall.objects.create(
            lead=lead, employee=self.sales_a, called_at=timezone.now(), outcome=LeadCall.Outcome.CONNECTED
        )
        LeadCall.objects.create(
            lead=lead, employee=self.sales_a, called_at=timezone.now(), outcome=LeadCall.Outcome.NOT_CONNECTED
        )
        LeadFollowUp.objects.create(
            lead=lead,
            assigned_to=self.sales_a,
            due_at=timezone.now(),
            is_done=True,
            completed_at=timezone.now(),
            created_by=self.admin,
        )
        dealer = Customer.objects.create(
            customer_name="P5",
            company_name="P5 Co",
            mobile="9115000001",
            billing_address="x",
            state="UP",
            city="Noida",
            pincode="201301",
        )
        LeadConversion.objects.create(
            lead=lead, kind=LeadConversion.Kind.DEALER, dealer=dealer, converted_by=self.sales_a
        )
        ProformaInvoice.objects.create(
            pi_number="PI-P5-1",
            customer=dealer,
            status=ProformaInvoice.Status.INVOICED,
            tax_invoice_number="INV-P5-1",
            tax_invoice_date=self.today,
            subtotal=Decimal("5000"),
            gst_amount=Decimal("900"),
            grand_total=Decimal("5900"),
        )
        Payment.objects.create(customer=dealer, amount=Decimal("1000"), received_on=self.today)
        data = self._get(self.admin, date_from=self.today.isoformat(), date_to=self.today.isoformat())
        self.assertIn("summary", data)
        self.assertIn("rows", data)
        row = self._rows_for(data, self.sales_a)[0]
        self.assertEqual(row["employee_name"], "Sales A")
        self.assertEqual(row["department"], "Sales North")
        self.assertEqual(row["attendance_status"], "present")
        self.assertEqual(row["check_in"], "09:10")
        self.assertEqual(row["check_out"], "18:00")
        self.assertEqual(row["working_minutes"], 530)
        self.assertTrue(row["is_late"])
        self.assertEqual(row["late_minutes"], 10)
        self.assertEqual(row["calls_made"], 2)
        self.assertEqual(row["connected_calls"], 1)
        self.assertEqual(row["followups_completed"], 1)
        self.assertEqual(row["leads_assigned"], 1)
        self.assertEqual(row["leads_won"], 1)
        self.assertEqual(row["actual_sales_revenue"], 5000.0)
        self.assertEqual(row["collections_received"], 1000.0)
        self.assertTrue(row["crm_recorded"])

    def test_date_range_returns_one_row_per_employee_day(self):
        Attendance.objects.create(
            user=self.sales_a,
            date=self.yesterday,
            check_in=time(9, 0),
            check_out=time(17, 0),
            status=Attendance.Status.PRESENT,
            working_minutes=480,
        )
        data = self._get(
            self.admin,
            date_from=self.yesterday.isoformat(),
            date_to=self.today.isoformat(),
            employee_id=self.sales_a.id,
        )
        days = {r["date"] for r in data["rows"]}
        self.assertEqual(days, {self.yesterday.isoformat(), self.today.isoformat()})
        self.assertEqual(len(data["rows"]), 2)

    def test_unmarked_is_not_absent(self):
        data = self._get(self.admin, date_from=self.today.isoformat(), date_to=self.today.isoformat())
        row = self._rows_for(data, self.sales_b)[0]
        self.assertEqual(row["attendance_status"], "unmarked")
        self.assertFalse(row["attendance_available"])
        self.assertIsNone(row["check_in"])
        self.assertIsNone(row["working_minutes"])
        self.assertIsNone(row["is_late"])
        self.assertEqual(data["summary"]["absent"], 0)
        self.assertGreaterEqual(data["summary"]["unmarked"], 1)

    def test_leave_and_holiday_display_do_not_write_attendance(self):
        LeaveRequest.objects.create(
            user=self.sales_b,
            kind=LeaveRequest.Kind.CASUAL,
            start_date=self.today,
            end_date=self.today,
            days=1,
            status=LeaveRequest.Status.APPROVED,
            reason="personal",
        )
        CompanyEvent.objects.create(
            title="Test Holiday",
            kind=CompanyEvent.Kind.HOLIDAY,
            date=self.today,
            is_active=True,
        )
        before = Attendance.objects.filter(user=self.sales_b, date=self.today).count()
        data = self._get(self.admin, date_from=self.today.isoformat(), date_to=self.today.isoformat())
        after = Attendance.objects.filter(user=self.sales_b, date=self.today).count()
        self.assertEqual(before, 0)
        self.assertEqual(after, 0)
        row = self._rows_for(data, self.sales_b)[0]
        self.assertEqual(row["attendance_status"], "unmarked")
        self.assertTrue(row["on_leave"])
        self.assertEqual(row["leave"]["kind"], "casual")
        self.assertTrue(row["is_holiday"])
        self.assertEqual(row["holiday"]["title"], "Test Holiday")

    def test_sales_sees_only_own_productivity(self):
        data = self._get(self.sales_a, date_from=self.today.isoformat(), date_to=self.today.isoformat())
        ids = {r["employee_id_pk"] for r in data["rows"]}
        self.assertEqual(ids, {self.sales_a.id})

    def test_counselling_sees_only_own_productivity(self):
        data = self._get(self.counselling, date_from=self.today.isoformat(), date_to=self.today.isoformat())
        ids = {r["employee_id_pk"] for r in data["rows"]}
        self.assertEqual(ids, {self.counselling.id})

    def test_manager_sees_shared_sales_team(self):
        data = self._get(self.manager, date_from=self.today.isoformat(), date_to=self.today.isoformat())
        ids = {r["employee_id_pk"] for r in data["rows"]}
        self.assertIn(self.sales_a.id, ids)
        self.assertIn(self.sales_b.id, ids)
        self.assertIn(self.counselling.id, ids)
        self.assertIn(self.manager.id, ids)
        self.assertNotIn(self.tech.id, ids)
        self.assertNotIn(self.dealer.id, ids)

    def test_md_company_wide_read_only_get(self):
        data = self._get(self.md, date_from=self.today.isoformat(), date_to=self.today.isoformat())
        ids = {r["employee_id_pk"] for r in data["rows"]}
        self.assertIn(self.sales_a.id, ids)
        self.assertIn(self.tech.id, ids)

    def test_expected_budget_not_counted_as_revenue(self):
        Lead.objects.create(
            company_name="Budget Co",
            contact_person="B",
            mobile="9115000099",
            assigned_to=self.sales_a,
            expected_budget="888888",
            created_by=self.admin,
        )
        data = self._get(
            self.admin,
            date_from=self.today.isoformat(),
            date_to=self.today.isoformat(),
            employee_id=self.sales_a.id,
        )
        row = self._rows_for(data, self.sales_a)[0]
        self.assertEqual(row["actual_sales_revenue"], 0.0)

    def test_department_filter(self):
        data = self._get(
            self.admin,
            date_from=self.today.isoformat(),
            date_to=self.today.isoformat(),
            department="Sales North",
        )
        ids = {r["employee_id_pk"] for r in data["rows"]}
        self.assertEqual(ids, {self.sales_a.id})

    def test_dealer_cannot_punch_or_read_productivity(self):
        self.client.force_authenticate(self.dealer)
        punch = self.client.post("/api/attendance/check_in/", {}, format="json")
        self.assertIn(punch.status_code, (403, 401))
        midday = self.client.post("/api/attendance/midday/", {}, format="json")
        self.assertIn(midday.status_code, (403, 401))
        checkout = self.client.post("/api/attendance/check_out/", {}, format="json")
        self.assertIn(checkout.status_code, (403, 401))
        prod = self.client.get("/api/attendance/daily_productivity/")
        self.assertIn(prod.status_code, (403, 401))
        self.assertFalse(Attendance.objects.filter(user=self.dealer).exists())

    def test_notify_followup_kind_and_same_day_dedupe(self):
        n1 = notify(
            self.sales_a,
            "followup",
            "Call back requested LD1",
            "Co",
            link="/crm/leads/1",
        )
        n2 = notify(
            self.sales_a,
            "follow_up",
            "Call back requested LD1 again",
            "Co",
            link="/crm/leads/1",
        )
        self.assertEqual(n1.id, n2.id)
        self.assertEqual(n1.kind, Notification.Kind.FOLLOW_UP)
        self.assertEqual(
            Notification.objects.filter(user=self.sales_a, kind=Notification.Kind.FOLLOW_UP).count(),
            1,
        )

    def test_excel_export_uses_same_filters(self):
        self.client.force_authenticate(self.admin)
        res = self.client.get(
            "/api/attendance/daily_productivity/",
            {
                "date_from": self.today.isoformat(),
                "date_to": self.today.isoformat(),
                "employee_id": self.sales_a.id,
                "export": "xlsx",
            },
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn("spreadsheetml", res["Content-Type"])
        from io import BytesIO

        wb = load_workbook(BytesIO(res.content))
        ws = wb.active
        headers = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
        self.assertIn("Actual Sales Revenue", headers)
        self.assertIn("Collections Received", headers)
        self.assertGreaterEqual(ws.max_row, 2)
