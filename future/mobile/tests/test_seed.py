from datetime import date
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_last_day, getdate
from hrms.hr.doctype.leave_application.leave_application import get_leave_balance_on

from future.mobile.tests import seed
from future.mobile.tests.seed import (
	ADVANCE_ACCOUNT,
	COMPANY,
	EMPLOYEE_USER,
	EVENING_SHIFT,
	EXPENSE_ACCOUNTS,
	EXPENSE_PAYABLE_ACCOUNT,
	HR_USER,
	MANAGER_USER,
	PAYSLIP_BASES,
	SALARY_STRUCTURE,
	SEED_ATTENDANCE_PATTERN,
	run,
	seeded_attendance_month,
	seeded_payslip_months,
)


def _conf(**overrides):
	"""frappe.conf with [overrides] applied, for the duration of a with-block."""
	return patch.object(frappe.local, "conf", frappe._dict({**frappe.local.conf, **overrides}))


def _set_joining(test, user, value):
	"""Set an Employee's date_of_joining for one test, restoring it afterwards."""
	before = frappe.db.get_value("Employee", {"user_id": user}, "date_of_joining")
	test.addCleanup(frappe.db.set_value, "Employee", {"user_id": user}, "date_of_joining", before)
	frappe.db.set_value("Employee", {"user_id": user}, "date_of_joining", value)


class TestSeed(IntegrationTestCase):
	def test_refuses_on_a_site_without_allow_tests_or_hr_api_allow_seed(self):
		# It creates users with a known password and writes global Payroll Settings: never on a
		# production site, and developer_mode alone is not an opt-in.
		for conf in (
			{"allow_tests": False, "hr_api_allow_seed": 0, "developer_mode": 0},
			{"allow_tests": False, "hr_api_allow_seed": 0, "developer_mode": 1},
		):
			with self.subTest(**conf), _conf(**conf):
				with self.assertRaisesRegex(frappe.PermissionError, "hr_api_allow_seed"):
					run()

	def test_runs_on_a_site_with_hr_api_allow_seed(self):
		with _conf(allow_tests=False, hr_api_allow_seed=1, developer_mode=0):
			self.assertEqual(run()["company"], "Al Noor Trading LLC")

	def test_sets_the_advance_account_even_when_already_receivable(self):
		run()
		frappe.db.set_value("Company", COMPANY, "default_employee_advance_account", None)
		self.assertEqual(frappe.db.get_value("Account", ADVANCE_ACCOUNT, "account_type"), "Receivable")
		run()
		self.assertEqual(
			frappe.db.get_value("Company", COMPANY, "default_employee_advance_account"), ADVANCE_ACCOUNT
		)

	def test_fiscal_year_beside_a_differently_dated_one_of_the_same_name(self):
		"""A site whose "2061" runs April 2061 to March 2062: a slip in February 2061 gets a short
		"2061 (ANT)" year from January to March, which overlaps nothing."""
		self.addCleanup(frappe.db.delete, "Fiscal Year", {"year": ("like", "206%")})
		frappe.get_doc(
			{
				"doctype": "Fiscal Year",
				"year": "2061",
				"year_start_date": "2061-04-01",
				"year_end_date": "2062-03-31",
			}
		).insert(ignore_permissions=True)
		seed._fiscal_year(date(2061, 2, 1))
		row = frappe.db.get_value(
			"Fiscal Year", "2061 (ANT)", ["year_start_date", "year_end_date", "is_short_year"], as_dict=True
		)
		self.assertEqual(
			(row.year_start_date, row.year_end_date, row.is_short_year),
			(date(2061, 1, 1), date(2061, 3, 31), 1),
		)
		seed._fiscal_year(date(2061, 3, 1))  # covered now: nothing new
		seed._fiscal_year(date(2061, 6, 1))
		self.assertEqual(frappe.db.count("Fiscal Year", {"year": ("like", "2061%")}), 2)
		# A free calendar year is a full year under the plain name.
		seed._fiscal_year(date(2063, 5, 1))
		self.assertEqual(
			frappe.db.get_value("Fiscal Year", "2063", ["year_start_date", "year_end_date", "is_short_year"]),
			(date(2063, 1, 1), date(2063, 12, 31), 0),
		)

	def test_run_is_idempotent(self):
		a = run()
		b = run()
		self.assertEqual(a, b)
		self.assertEqual(frappe.db.count("Employee", {"company": a["company"]}), 3)

	def test_employee_links(self):
		result = run()
		emp = frappe.get_doc("Employee", {"user_id": "fatma@alnoor.test"})
		self.assertEqual(emp.name, result["employee"])
		self.assertEqual(emp.reports_to, result["manager"])
		self.assertEqual(emp.leave_approver, "salim@alnoor.test")
		self.assertEqual(emp.expense_approver, "salim@alnoor.test")
		self.assertEqual(emp.status, "Active")
		self.assertEqual(frappe.db.get_value("Department", emp.department, "company"), run()["company"])
		manager = frappe.get_doc("Employee", result["manager"])
		self.assertEqual(frappe.db.get_value("Department", manager.department, "company"), result["company"])

	def test_geofence_ready(self):
		result = run()
		loc = frappe.get_doc("Shift Location", "Head Office")
		self.assertEqual(loc.latitude, 23.5880)
		self.assertEqual(loc.longitude, 58.3829)
		self.assertEqual(loc.checkin_radius, 100)
		self.assertTrue(
			frappe.db.exists(
				"Shift Assignment",
				{
					"employee": result["employee"],
					"shift_location": "Head Office",
					"status": "Active",
					"docstatus": 1,
				},
			)
		)
		self.assertEqual(frappe.db.get_single_value("HR Settings", "allow_geolocation_tracking"), 1)
		self.assertEqual(
			frappe.db.get_single_value("HR Settings", "allow_employee_checkin_from_mobile_app"), 1
		)


def _working_days(employee, month):
	hl = frappe.db.get_value("Company", "Al Noor Trading LLC", "default_holiday_list")
	holidays = {getdate(d) for d in frappe.get_all("Holiday", filters={"parent": hl}, pluck="holiday_date")}
	day, last, days = month, getdate(get_last_day(month)), []
	while day <= last:
		if day.weekday() not in (4, 5) and day not in holidays:
			days.append(day)
		day = getdate(frappe.utils.add_days(day, 1))
	return days


class TestSeedAttendanceAndShift(IntegrationTestCase):
	def _check_pattern(self, result):
		month = getdate(result["attendance_month"] + "-01")
		rows = frappe.get_all(
			"Attendance",
			filters={
				"employee": result["employee"],
				"attendance_date": ["between", [month, get_last_day(month)]],
			},
			fields=["attendance_date", "status", "half_day_status", "leave_type", "docstatus"],
			order_by="attendance_date",
		)
		working = _working_days(result["employee"], month)
		self.assertEqual([getdate(r.attendance_date) for r in rows], working)
		n = len(SEED_ATTENDANCE_PATTERN)
		self.assertEqual([r.status for r in rows[:n]], list(SEED_ATTENDANCE_PATTERN))
		self.assertTrue(all(r.status == "Present" for r in rows[n:]))
		self.assertTrue(all(r.docstatus == 1 for r in rows))
		self.assertTrue(all(r.attendance_date.weekday() not in (4, 5) for r in rows))
		for r in rows:
			if r.status == "Half Day":
				self.assertEqual(r.half_day_status, "Absent")
			if r.status == "On Leave":
				self.assertEqual(r.leave_type, "Annual Leave")

	def test_seed_attendance_pattern(self):
		self._check_pattern(run())

	def test_seed_attendance_month_is_previous_month(self):
		self.assertEqual(seeded_attendance_month(date(2026, 10, 6)), date(2026, 9, 1))
		self.assertEqual(seeded_attendance_month(date(2026, 1, 15)), date(2025, 12, 1))

	def test_seed_attendance_works_in_january(self):
		year = frappe.utils.now_datetime().year
		# An employee who joined on 1 January of this year: the seed must move it back
		_set_joining(self, "fatma@alnoor.test", f"{year}-01-01")
		with (
			patch.object(seed, "nowdate", return_value=f"{year}-01-15"),
			patch.object(
				seed, "now_datetime", return_value=frappe.utils.get_datetime(f"{year}-01-15 09:00:00")
			),
		):
			result = run()
		self.assertEqual(result["attendance_month"], f"{year - 1}-12")
		self._check_pattern(result)

	def test_seed_attendance_idempotent(self):
		result = run()
		count = frappe.db.count("Attendance", {"employee": result["employee"]})
		run()
		self.assertEqual(frappe.db.count("Attendance", {"employee": result["employee"]}), count)

	def test_seed_shift_setup(self):
		result = run()
		self.assertEqual(result["evening_shift"], EVENING_SHIFT)
		shift = frappe.get_doc("Shift Type", EVENING_SHIFT)
		self.assertEqual(str(shift.start_time), "17:00:00")
		self.assertEqual(str(shift.end_time), "23:00:00")
		self.assertEqual(frappe.db.get_single_value("HR Settings", "allow_multiple_shift_assignments"), 1)
		self.assertEqual(
			frappe.db.get_value("Employee", result["employee"], "shift_request_approver"), MANAGER_USER
		)

	def test_seed_hr_user(self):
		result = run()
		self.assertIn("HR User", frappe.get_roles(HR_USER))
		self.assertEqual(frappe.db.get_value("Employee", result["hr_employee"], "status"), "Active")
		for field in ("leave_approver", "expense_approver", "shift_request_approver"):
			self.assertFalse(frappe.db.exists("Employee", {field: HR_USER}))
		# HR is not restricted to their own Employee (ERPNext's default for an employee's user).
		self.assertFalse(frappe.db.exists("User Permission", {"user": HR_USER, "allow": "Employee"}))
		self.assertEqual(frappe.db.get_value("Employee", result["hr_employee"], "create_user_permission"), 0)
		frappe.set_user(HR_USER)
		try:
			self.assertTrue(frappe.has_permission("Employee", "read", doc=result["employee"]))
		finally:
			frappe.set_user("Administrator")

	def test_seed_leaves_earlier_data(self):
		"""The Plan 4 seed (expense, advance and payroll setup) leaves the Plan 2/3 data alone."""
		result = run()
		before = _earlier_data(result["employee"])
		run()
		self.assertEqual(_earlier_data(result["employee"]), before)
		year = frappe.utils.now_datetime().year
		for leave_type, days in (("Annual Leave", 30), ("Sick Leave", 10)):
			self.assertEqual(
				frappe.db.get_value(
					"Leave Allocation",
					{
						"employee": result["employee"],
						"leave_type": leave_type,
						"docstatus": 1,
						"from_date": f"{year}-01-01",
					},
					"new_leaves_allocated",
				),
				days,
			)


def _earlier_data(employee):
	today = getdate(frappe.utils.nowdate())
	return {
		"balances": {lt: get_leave_balance_on(employee, lt, today) for lt in ("Annual Leave", "Sick Leave")},
		"attendance": frappe.get_all(
			"Attendance",
			filters={"employee": employee},
			fields=["name", "attendance_date", "status", "docstatus", "modified"],
			order_by="name",
		),
		"shifts": frappe.get_all(
			"Shift Assignment",
			filters={"employee": employee},
			fields=["name", "shift_type", "start_date", "end_date", "docstatus", "modified"],
			order_by="name",
		),
	}


def _employee(user):
	return frappe.db.get_value("Employee", {"user_id": user, "company": COMPANY})


def _slips(employee, docstatus):
	return frappe.get_all(
		"Salary Slip",
		filters={"employee": employee, "docstatus": docstatus},
		fields=["name", "start_date", "end_date", "gross_pay", "total_deduction", "net_pay"],
		order_by="start_date desc",
	)


def _lines(slip):
	return {
		row.abbr: row.amount
		for row in frappe.get_all(
			"Salary Detail",
			filters={"parent": slip, "parenttype": "Salary Slip"},
			fields=["abbr", "amount"],
		)
	}


class TestSeedExpenseAndPayroll(IntegrationTestCase):
	def test_seed_expense_accounts(self):
		run()
		self.assertEqual(
			set(EXPENSE_ACCOUNTS),
			{"Travel", "Calls", "Food", "Medical", "Others"},
		)
		for expense_type, account in EXPENSE_ACCOUNTS.items():
			rows = frappe.get_all(
				"Expense Claim Account",
				filters={"parent": expense_type, "parenttype": "Expense Claim Type", "company": COMPANY},
				pluck="default_account",
			)
			self.assertEqual(rows, [f"{account} - ANT"], expense_type)
			self.assertEqual(frappe.db.get_value("Account", rows[0], "root_type"), "Expense")
		self.assertEqual(
			frappe.db.get_value("Company", COMPANY, "default_expense_claim_payable_account"),
			EXPENSE_PAYABLE_ACCOUNT,
		)
		self.assertEqual(EXPENSE_PAYABLE_ACCOUNT, "Creditors - ANT")
		self.assertEqual(ADVANCE_ACCOUNT, "Employee Advances - ANT")
		self.assertEqual(frappe.db.get_value("Account", ADVANCE_ACCOUNT, "account_type"), "Receivable")

	def test_seed_payslips(self):
		result = run()
		self.assertEqual(result["salary_structure"], SALARY_STRUCTURE)
		self.assertEqual(frappe.db.get_value("Salary Structure", SALARY_STRUCTURE, "docstatus"), 1)
		self.assertEqual(frappe.db.get_single_value("Payroll Settings", "email_salary_slip_to_employee"), 0)
		today = getdate(frappe.utils.nowdate())
		fatma, salim = _employee(EMPLOYEE_USER), _employee(MANAGER_USER)
		self.assertEqual(PAYSLIP_BASES, {EMPLOYEE_USER: 800, MANAGER_USER: 1600})

		joining = getdate(frappe.db.get_value("Employee", fatma, "date_of_joining"))
		months = seeded_payslip_months(today, joining, 2)
		self.assertEqual(len(months), 2)
		submitted = [s for s in _slips(fatma, 1) if getdate(s.start_date) in months]
		self.assertEqual([getdate(s.start_date) for s in submitted], months)
		for slip in submitted:
			self.assertEqual(getdate(slip.end_date), getdate(get_last_day(slip.start_date)))
			self.assertEqual(slip.gross_pay, 1000.0)
			self.assertEqual(slip.total_deduction, 56.0)
			self.assertEqual(slip.net_pay, 944.0)
			self.assertEqual(_lines(slip.name), {"B": 800.0, "HA": 200.0, "SS": 56.0})
		current = frappe.utils.get_first_day(today)
		drafts = [s for s in _slips(fatma, 0) if getdate(s.start_date) == current]
		self.assertEqual(len(drafts), 1)
		self.assertEqual(drafts[0].net_pay, 944.0)

		joining = getdate(frappe.db.get_value("Employee", salim, "date_of_joining"))
		(month,) = seeded_payslip_months(today, joining, 1)
		salim_slips = [s for s in _slips(salim, 1) if getdate(s.start_date) == month]
		self.assertEqual(len(salim_slips), 1)
		self.assertEqual(salim_slips[0].gross_pay, 2000.0)
		self.assertEqual(salim_slips[0].total_deduction, 112.0)
		self.assertEqual(salim_slips[0].net_pay, 1888.0)
		self.assertFalse(frappe.db.exists("Salary Slip", {"employee": salim, "docstatus": 0}))

		self.assertEqual(
			sorted(result["payslips"][fatma]), sorted([s.name for s in submitted] + [drafts[0].name])
		)
		self.assertEqual(result["payslips"][salim], [salim_slips[0].name])

	def test_seed_payslips_idempotent(self):
		a = run()

		def counts():
			return (
				frappe.db.count("Salary Slip", {"docstatus": ["!=", 2]}),
				frappe.db.count("Salary Structure Assignment", {"docstatus": 1}),
				frappe.db.count("Salary Structure", {"name": SALARY_STRUCTURE}),
			)

		before = counts()
		b = run()
		self.assertEqual(counts(), before)
		self.assertEqual(a["payslips"], b["payslips"])

	def test_seeded_payslip_months(self):
		self.assertEqual(
			seeded_payslip_months(date(2026, 10, 6), date(2026, 1, 1), 2),
			[date(2026, 9, 1), date(2026, 8, 1)],
		)
		self.assertEqual(seeded_payslip_months(date(2026, 2, 10), date(2026, 1, 1), 2), [date(2026, 1, 1)])
		self.assertEqual(
			seeded_payslip_months(date(2026, 1, 31), date(2025, 1, 15), 2),
			[date(2025, 12, 1), date(2025, 11, 1)],
		)
		self.assertEqual(seeded_payslip_months(date(2026, 1, 31), date(2026, 1, 1), 2), [])

	def test_seed_payslips_in_january(self):
		"""A January run (joining dates as late as 1 January) still seeds two full months, which fall
		in last year, and a draft for January."""
		year = frappe.utils.now_datetime().year
		_set_joining(self, EMPLOYEE_USER, f"{year}-01-01")
		_set_joining(self, MANAGER_USER, f"{year}-01-01")
		with (
			patch.object(seed, "nowdate", return_value=f"{year}-01-31"),
			patch.object(
				seed, "now_datetime", return_value=frappe.utils.get_datetime(f"{year}-01-31 09:00:00")
			),
		):
			result = run()
		fatma, salim = _employee(EMPLOYEE_USER), _employee(MANAGER_USER)
		starts = {
			getdate(s.start_date): s
			for s in _slips(fatma, 1)
			if getdate(s.start_date) >= getdate(f"{year - 1}-11-01")
		}
		self.assertIn(getdate(f"{year - 1}-12-01"), starts)
		self.assertIn(getdate(f"{year - 1}-11-01"), starts)
		self.assertTrue(all(s.net_pay == 944.0 for s in starts.values()))
		self.assertTrue(
			frappe.db.exists(
				"Salary Slip", {"employee": fatma, "docstatus": 0, "start_date": f"{year}-01-01"}
			)
		)
		self.assertTrue(
			frappe.db.exists(
				"Salary Slip",
				{"employee": salim, "docstatus": 1, "start_date": f"{year - 1}-12-01", "net_pay": 1888.0},
			)
		)
		self.assertEqual(len(result["payslips"][fatma]), 3)
