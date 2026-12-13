from datetime import date

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_months, get_last_day

from future.mobile.connect import allocations
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

CL, SL = "Test Connect CL", "Test Connect SL"
MONTH = date(2031, 3, 1)


def _leave_type(name):
	if not frappe.db.exists("Leave Type", name):
		frappe.get_doc(
			{"doctype": "Leave Type", "leave_type_name": name, "is_carry_forward": 1}
		).insert(ignore_permissions=True)


def _employee(first, status="Active", joining="2020-01-01"):
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"first_name": first,
			"last_name": "Alloc",
			"gender": "Female",
			"date_of_birth": "1990-01-01",
			"date_of_joining": joining,
			"company": seed.COMPANY,
			"status": status,
			"relieving_date": "2025-01-01" if status == "Left" else None,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


class TestConnectAllocations(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()

	def setUp(self):
		for name in (CL, SL):
			_leave_type(name)
		frappe.db.set_single_value(
			"Future Connect Settings",
			{
				"cl_leave_type": CL,
				"sl_leave_type": SL,
				"cl_days_per_month": 1,
				"sl_days_per_month": 1,
			},
		)
		clear_settings_cache()
		self.a = _employee("Aaa")
		self.b = _employee("Bbb")

	def tearDown(self):
		clear_settings_cache()

	def _allocs(self, employee, leave_type=None):
		filters = {"employee": employee, "docstatus": 1}
		if leave_type:
			filters["leave_type"] = leave_type
		return frappe.get_all(
			"Leave Allocation",
			filters=filters,
			fields=["leave_type", "new_leaves_allocated", "from_date", "to_date"],
		)

	def test_allocates_cl_and_sl_for_each_active_employee(self):
		allocations.allocate_month(MONTH)
		total = 0
		for emp in (self.a, self.b):
			rows = self._allocs(emp)
			total += len(rows)
			self.assertEqual({r.leave_type for r in rows}, {CL, SL})
			for r in rows:
				self.assertEqual(r.new_leaves_allocated, 1)
				self.assertEqual(r.from_date, MONTH)
				self.assertEqual(r.to_date, get_last_day(MONTH))
		self.assertEqual(total, 4)

	def test_second_run_creates_nothing(self):
		self.assertGreaterEqual(allocations.allocate_month(MONTH), 4)
		self.assertEqual(allocations.allocate_month(MONTH), 0)

	def test_left_employee_skipped(self):
		left = _employee("Left", status="Left")
		late = _employee("Late", joining="2031-04-02")
		allocations.allocate_month(MONTH)
		self.assertEqual(self._allocs(left), [])
		self.assertEqual(self._allocs(late), [])
		self.assertEqual(len(self._allocs(self.a)), 2)

	def test_unused_cl_lapses(self):
		from hrms.hr.doctype.leave_application.leave_application import get_leave_balance_on

		allocations.allocate_month(MONTH)
		self.assertEqual(get_leave_balance_on(self.a, CL, MONTH), 1)
		self.assertEqual(get_leave_balance_on(self.a, CL, add_months(MONTH, 1)), 0)

	def test_missing_leave_type_is_skipped_not_raised(self):
		frappe.db.set_single_value("Future Connect Settings", "sl_leave_type", "No Such Type")
		clear_settings_cache()
		allocations.allocate_month(MONTH)
		self.assertEqual({r.leave_type for r in self._allocs(self.a)}, {CL})

	def test_one_failure_does_not_stop_others(self):
		real_submit = frappe.model.document.Document.submit

		def flaky(self_doc, *a, **kw):
			if self_doc.doctype == "Leave Allocation" and self_doc.employee == self.a:
				frappe.throw("boom")
			return real_submit(self_doc, *a, **kw)

		frappe.model.document.Document.submit = flaky
		try:
			allocations.allocate_month(MONTH)
		finally:
			frappe.model.document.Document.submit = real_submit
		self.assertEqual(self._allocs(self.a), [])
		self.assertEqual(len(self._allocs(self.b)), 2)
