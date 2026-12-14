from datetime import date
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, get_last_day, getdate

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
			"custom_payroll_group": "Staff",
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


class TestConnectAllocations(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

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
				"joiner_cutoff_day": 15,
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

	def test_joiner_cutoff(self):
		early = _employee("Early", joining=add_days(MONTH, 9))  # the 10th
		late = _employee("Lateish", joining=add_days(MONTH, 19))  # the 20th
		allocations.allocate_month(MONTH)
		self.assertEqual(len(self._allocs(early)), 2)
		self.assertEqual(self._allocs(late), [])
		allocations.allocate_month(add_months(MONTH, 1))
		self.assertEqual(len(self._allocs(late)), 2)

	def test_joiner_cutoff_zero_always_allocates(self):
		frappe.db.set_single_value("Future Connect Settings", "joiner_cutoff_day", 0)
		clear_settings_cache()
		late = _employee("Lateish", joining=add_days(MONTH, 19))
		allocations.allocate_month(MONTH)
		self.assertEqual(len(self._allocs(late)), 2)

	def test_unused_cl_lapses(self):
		from hrms.hr.doctype.leave_application.leave_application import (
			get_leave_balance_on,
		)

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


COMP = "Test Connect Comp Off"


class TestCompOffValidity(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()

	def setUp(self):
		_leave_type(COMP)
		frappe.db.set_single_value(
			"Future Connect Settings", {"comp_off_leave_type": COMP, "comp_off_valid_days": 60}
		)
		clear_settings_cache()
		self.emp = _employee("Comp")
		holiday_list = frappe.db.get_value("Company", seed.COMPANY, "default_holiday_list")
		hl = frappe.get_doc("Holiday List", holiday_list)
		have = {str(h.holiday_date) for h in hl.holidays}
		for day in ("2026-12-06", "2026-12-07", "2026-12-20"):
			if day not in have:
				hl.append("holidays", {"holiday_date": day, "description": "Test comp-off"})
		hl.save(ignore_permissions=True)
		frappe.db.set_value("Employee", self.emp, "holiday_list", holiday_list)

	def tearDown(self):
		clear_settings_cache()

	@classmethod
	def tearDownClass(cls):
		# the holidays added to the shared holiday list would stop other modules' leave tests
		frappe.db.delete("Holiday", {"description": "Test comp-off"})
		frappe.db.commit()
		super().tearDownClass()

	def _approve(self, worked, worked_end=None):
		# HRMS refuses future work dates, so its notion of today is moved past the worked dates.
		with patch("hrms.hr.utils.nowdate", return_value="2026-12-31"):
			return self._approve_now(worked, worked_end)

	def _approve_now(self, worked, worked_end=None):
		worked_end = worked_end or worked
		day = getdate(worked)
		while day <= getdate(worked_end):
			frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": self.emp,
					"attendance_date": day,
					"status": "Present",
					"company": seed.COMPANY,
				}
			).submit()
			day = add_days(day, 1)
		request = frappe.get_doc(
			{
				"doctype": "Compensatory Leave Request",
				"employee": self.emp,
				"leave_type": COMP,
				"work_from_date": worked,
				"work_end_date": worked_end,
				"reason": "Worked on a holiday",
			}
		)
		request.insert(ignore_permissions=True)
		request.submit()
		return request

	def _entries(self):
		return [
			(str(r.from_date), str(r.to_date), r.leaves, r.is_expired)
			for r in frappe.get_all(
				"Leave Ledger Entry",
				filters={"employee": self.emp, "leave_type": COMP, "docstatus": 1},
				fields=["from_date", "to_date", "leaves", "is_expired"],
				order_by="from_date, creation",
			)
		]

	def _balance(self, day):
		from hrms.hr.doctype.leave_application.leave_application import (
			get_leave_balance_on,
		)

		return get_leave_balance_on(self.emp, COMP, day)

	def _take(self, day):
		frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.emp,
				"leave_type": COMP,
				"from_date": day,
				"to_date": day,
				"status": "Approved",
				"company": seed.COMPANY,
			}
		).insert(ignore_permissions=True).submit()

	def _two(self):
		first = self._approve("2026-12-06")
		second = self._approve("2026-12-20")
		return first, second

	def _balance_error(self, day):
		with self.assertRaises(frappe.ValidationError):
			self._take(day)

	def test_comp_off_expires_after_60_days(self):
		request = self._approve("2026-12-06")
		allocation = frappe.get_doc("Leave Allocation", request.leave_allocation)
		self.assertEqual(str(allocation.to_date), "2027-02-04")
		self.assertEqual(self._entries(), [("2026-12-07", "2027-02-04", 1, 0)])
		self.assertEqual(self._balance("2027-02-04"), 1)
		self.assertEqual(self._balance("2027-02-05"), 0)

	def test_multi_day_comp_off_expires_after_the_latest_worked_date(self):
		request = self._approve("2026-12-06", "2026-12-07")
		allocation = frappe.get_doc("Leave Allocation", request.leave_allocation)
		self.assertEqual(str(allocation.to_date), "2027-02-05")  # 2026-12-07 + 60 days

	def test_comp_offs_expire_together_after_the_latest_worked_date(self):
		self._two()
		self.assertEqual(
			{str(r.to_date) for r in frappe.get_all("Leave Allocation", {"employee": self.emp}, ["to_date"])},
			{"2027-02-18"},
		)
		self.assertEqual({e[1] for e in self._entries()}, {"2027-02-18"})
		self.assertEqual(self._balance("2027-02-10"), 2)
		self.assertEqual(self._balance("2027-02-18"), 2)
		self.assertEqual(self._balance("2027-02-19"), 0)

	def test_cancel_earlier_keeps_later(self):
		first, _second = self._two()
		first.reload().cancel()
		self.assertEqual(self._balance("2027-02-18"), 1)
		self.assertEqual(self._balance("2027-02-19"), 0)

	def test_leave_taken_reduces_the_shared_balance(self):
		self._two()
		self._take("2027-01-10")
		self.assertEqual(self._balance("2027-02-18"), 1)

	def test_future_dated_leave_respects_the_shared_expiry(self):
		self._two()
		self._take("2027-02-17")
		self._balance_error("2027-02-19")

	def test_other_leave_type_untouched(self):
		_leave_type("Test Connect Other")
		with patch("hrms.hr.utils.nowdate", return_value="2026-12-31"):
			frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": self.emp,
					"attendance_date": "2026-12-06",
					"status": "Present",
					"company": seed.COMPANY,
				}
			).submit()
			request = frappe.get_doc(
				{
					"doctype": "Compensatory Leave Request",
					"employee": self.emp,
					"leave_type": "Test Connect Other",
					"work_from_date": "2026-12-06",
					"work_end_date": "2026-12-06",
					"reason": "Other type",
				}
			)
			request.insert(ignore_permissions=True)
			request.submit()
		allocation = frappe.get_doc("Leave Allocation", request.leave_allocation)
		self.assertEqual(str(allocation.to_date), "2026-12-31")
		self.assertEqual(
			frappe.db.count("Leave Ledger Entry", {"employee": self.emp, "leave_type": "Test Connect Other"}), 1
		)
