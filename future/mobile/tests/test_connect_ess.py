"""Future ESS server additions (Task 12): the X-Future-App header, the MRF approvals tab only in ESS, the
salary structure of the session employee and the ESS home figures."""

from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, get_first_day, get_last_day, getdate, nowdate
from werkzeug.datastructures import Headers

from future.hr import salary_privacy
from future.hr.mrf.tests.utils import MrfTestCase
from future.mobile.api.v1 import approvals
from future.mobile.api.v1 import leave as v1_leave
from future.mobile.api.v1.attendance import _holidays
from future.mobile.connect import calendar, community, ess, home, salary
from future.mobile.connect.compoff import _leave_period
from future.mobile.connect.context import client_app
from future.mobile.tests import seed

DENIED = "You can only view your own payslips."


@contextmanager
def app_header(value):
	"""A web request carrying `X-Future-App: value` (None: no header, as Future Connect 1.0.3 sends)."""
	headers = Headers({"X-Future-App": value} if value is not None else {})
	request = frappe._dict(path="/api/method/x", headers=headers, host=None, method="GET")
	with patch.object(frappe.local, "request", request, create=True):
		yield


class TestEssApp(MrfTestCase):
	def setUp(self):
		super().setUp()
		# HR approves in one step here; the Director chain: future.hr.mrf.tests.test_mrf_chain
		self.set_settings(mrf_director_approval=0)

	def test_client_app_header(self):
		self.assertEqual(client_app(), "connect")  # no request at all (jobs, console)
		for value, expected in (
			(None, "connect"),
			("", "connect"),
			("connect", "connect"),
			("ess", "ess"),
			("ESS", "ess"),
			(" ess ", "ess"),
			("other", "connect"),
		):
			with app_header(value):
				self.assertEqual(client_app(), expected, value)
		# header names are case-insensitive
		request = frappe._dict(headers=Headers({"x-future-app": "ess"}))
		with patch.object(frappe.local, "request", request, create=True):
			self.assertEqual(client_app(), "ess")

	def test_mrf_tab_only_for_ess(self):
		name = self.raise_mrf()
		frappe.set_user(self.hr_manager)
		for value in (None, "connect"):  # Future Connect, 1.0.3 included: no MRF tab, no queue
			with app_header(value):
				self.assertNotIn("mrf", approvals.counts(), value)
				self.assertEqual(approvals.list("mrf"), [], value)
		with app_header("ess"):
			self.assertEqual(approvals.counts()["mrf"], 1)
			self.assertEqual([r["name"] for r in approvals.list("mrf")], [name])
			detail = approvals.get("mrf", name)
			self.assertEqual(detail["actions"], ["approve", "reject", "clarify"])
			out = approvals.act("mrf", name, "approve")
			self.assertEqual(out["status"], "Approved")
		# deciders who are not HR Managers get no tab in ESS either
		for user in (self.hr_user, self.hod_user, self.mgmt_user, self.requester_user):
			frappe.set_user(user)
			with app_header("ess"):
				self.assertNotIn("mrf", approvals.counts(), user)

	def test_mrf_approve_flag(self):
		self.set_settings(mrf_enabled=1)
		self.assertTrue(home.services(self.hr_manager)["mrf_approve"])
		for user in (self.hr_user, self.hod_user, self.mgmt_user, self.requester_user, self.emp_user):
			self.assertFalse(home.services(user)["mrf_approve"], user)
		self.set_settings(mrf_enabled=0)
		self.assertFalse(home.services(self.hr_manager)["mrf_approve"])

	def test_disabled_services_unaffected(self):
		"""With Performance, Goals and MRF off, ESS home still answers (figures, announcements) and every
		flag is off; Future Connect's bootstrap keeps its services key."""
		self.set_settings(
			performance_enabled=0, goals_enabled=0, mrf_enabled=0, jobs_enabled=0, referrals_enabled=0
		)
		frappe.set_user(self.hr_manager)
		hr_emp = self._emp("Hrmgr", self.hr_manager)
		self.assertTrue(hr_emp)
		with app_header("ess"):
			out = ess.home()
			self.assertNotIn("mrf", approvals.counts())
		self.assertEqual(
			set(out),
			{
				"days_present_month",
				"leave_taken_year",
				"leave_balance",
				"announcements",
				"services",
				"server_time",
			},
		)
		self.assertFalse(any(out["services"].values()), out["services"])
		self.assertIn("mrf_approve", out["services"])
		self.assertEqual(out["services"], home.services(self.hr_manager))
		self.assertIsNone(salary.structure())  # no assignment: nothing, not an error
		frappe.set_user("Administrator")
		self.set_settings(mrf_enabled=1)
		frappe.set_user(self.hr_manager)
		with app_header("ess"):
			flags = ess.home()["services"]
		self.assertTrue(flags["mrf_approve"])
		self.assertFalse(flags["performance"] or flags["goals"])


class TestEssSalaryAndHome(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()
		frappe.db.commit()
		cls.fatma = cls.seed["employee"]

	def setUp(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		getattr(frappe.local, "request_cache", {}).clear()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	# --- salary structure

	def test_structure_components_and_totals(self):
		ssa = frappe.get_all(
			"Salary Structure Assignment",
			filters={"employee": self.fatma, "docstatus": 1, "from_date": ("<=", nowdate())},
			fields=["from_date", "base", "currency"],
			order_by="from_date desc, creation desc",
			limit=1,
		)[0]
		out = salary.structure()
		base = flt(ssa.base)
		p = out["precision"]
		self.assertEqual(out["from_date"], str(ssa.from_date))
		self.assertEqual(out["currency"], ssa.currency)
		self.assertEqual(out["base"], base)
		# ANT Monthly (seed): B = base, HA = base x .25, SS = base x .07
		self.assertEqual(
			out["earnings"],
			[
				{"component": "Basic", "amount": base},
				{"component": "Housing Allowance", "amount": flt(base * 0.25, p)},
			],
		)
		self.assertEqual(out["deductions"], [{"component": "Social Security", "amount": flt(base * 0.07, p)}])
		self.assertEqual(out["gross"], flt(base * 1.25, p))
		self.assertEqual(out["total_deductions"], flt(base * 0.07, p))
		self.assertEqual(out["net"], flt(base * 1.25 - base * 0.07, p))
		self.assertEqual(
			set(out),
			{
				"from_date",
				"currency",
				"precision",
				"base",
				"earnings",
				"deductions",
				"gross",
				"total_deductions",
				"net",
			},
		)
		# no formula, condition or abbreviation reaches the app
		self.assertNotIn("formula", frappe.as_json(out))

	def test_structure_respects_salary_privacy(self):
		"""Salary privacy on, in a web request: the employee still reads their own structure (as their own
		payslips); when the privacy rules refuse the assignment, the same 403 as payslips."""
		with self._salary_privacy():
			self.assertTrue(salary.structure()["earnings"])
			with (
				patch.object(salary_privacy, "is_own", return_value=False),
				self.assertRaisesRegex(frappe.PermissionError, DENIED),
			):
				salary.structure()

	def test_structure_previews_the_current_month_and_saves_nothing(self):
		"""An assignment from a past fiscal year is previewed on this month; whatever HRMS msgprints while
		previewing (as "not in a valid Payroll Period") stays out of the response; no slip is saved."""
		hr_emp = self.seed["hr_employee"]
		past = getdate(add_days(get_first_day(nowdate()), -3 * 366)).replace(day=1)
		frappe.db.set_value("Employee", hr_emp, "date_of_joining", past)
		ssa = frappe.get_doc(
			{
				"doctype": "Salary Structure Assignment",
				"employee": hr_emp,
				"salary_structure": seed.SALARY_STRUCTURE,
				"company": seed.COMPANY,
				"currency": frappe.db.get_value("Company", seed.COMPANY, "default_currency"),
				"from_date": past,
				"base": 500,
			}
		)
		ssa.insert(ignore_permissions=True)
		ssa.submit()
		slips = frappe.db.count("Salary Slip")
		frappe.set_user(seed.HR_USER)
		frappe.local.message_log = [{"message": "earlier"}]
		posted = []
		real = salary._make_salary_slip

		def preview(*args, **kwargs):
			posted.append(getdate(kwargs["posting_date"]))
			frappe.msgprint("Start and end dates not in a valid Payroll Period, cannot calculate Income Tax.")
			return real(*args, **kwargs)

		with patch.object(salary, "_make_salary_slip", side_effect=preview):
			out = salary.structure()
		self.assertEqual(posted, [getdate(get_first_day(nowdate()))])
		self.assertEqual(frappe.local.message_log, [{"message": "earlier"}])  # the preview's are gone
		self.assertEqual(out["from_date"], str(past))
		self.assertEqual(out["gross"], 625)
		frappe.local.message_log = []
		salary.structure()  # unpatched
		self.assertEqual(frappe.local.message_log, [])
		self.assertEqual(frappe.db.count("Salary Slip"), slips)

	def test_structure_none_without_assignment(self):
		frappe.set_user(seed.HR_USER)
		hr_emp = self.seed["hr_employee"]
		self.assertFalse(
			frappe.db.exists("Salary Structure Assignment", {"employee": hr_emp, "docstatus": 1})
		)
		self.assertIsNone(salary.structure())
		# an assignment starting after today is not the current one
		frappe.set_user("Administrator")
		future = frappe.get_doc(
			{
				"doctype": "Salary Structure Assignment",
				"employee": hr_emp,
				"salary_structure": seed.SALARY_STRUCTURE,
				"company": seed.COMPANY,
				"currency": frappe.db.get_value("Company", seed.COMPANY, "default_currency"),
				"from_date": add_days(nowdate(), 40),
				"base": 500,
			}
		)
		future.insert(ignore_permissions=True)
		future.submit()
		frappe.set_user(seed.HR_USER)
		self.assertIsNone(salary.structure())

	# --- home

	def test_home_figures(self):
		today = getdate(nowdate())
		first, last = get_first_day(today), get_last_day(today)
		before = ess.home()
		holidays = _holidays(self.fatma, first, last)
		busy = set(
			frappe.get_all(
				"Attendance",
				filters={"employee": self.fatma, "attendance_date": ("between", [first, last])},
				pluck="attendance_date",
			)
		)
		busy |= {
			getdate(add_days(r.from_date, i))
			for r in frappe.get_all(
				"Leave Application",
				filters={"employee": self.fatma, "from_date": ("<=", last), "to_date": (">=", first)},
				fields=["from_date", "to_date"],
			)
			for i in range((getdate(r.to_date) - getdate(r.from_date)).days + 1)
		}
		month_days = [getdate(add_days(first, i)) for i in range((last - first).days + 1)]
		free = [d for d in month_days if d not in busy and d not in holidays]
		holiday = next(d for d in month_days if d in holidays and d not in busy)
		self.assertGreaterEqual(len(free), 7, "need seven free working days this month")
		for day, status, docstatus in zip(
			free[:5],
			("Present", "Half Day", "Work From Home", "Absent", "Present"),
			(1, 1, 1, 1, 0),  # a draft does not count
			strict=True,
		):
			self._attendance(day, status, docstatus)
		# Connect's calendar rules: a regularised day is present, a holiday stays a holiday even with
		# attendance, and an approved leave beats attendance on its day
		self._regularisation(free[5])
		self._attendance(holiday, "Present", 1)
		self._attendance(free[6], "Present", 1)
		self._leave(free[6], free[6], 1, "Approved", 1)

		start, _end = _leave_period(seed.COMPANY)
		self._leave(start, add_days(start, 1), 2, "Approved", 1)
		self._leave(add_days(start, 3), add_days(start, 3), 1, "Open", 0)  # pending
		self._leave(add_days(start, 5), add_days(start, 5), 1, "Rejected", 1)
		self._leave(add_days(start, -40), add_days(start, -39), 2, "Approved", 1)  # last leave year

		out = ess.home()
		self.assertEqual(out["days_present_month"], calendar.month()["summary"]["present"])
		self.assertEqual(out["days_present_month"] - before["days_present_month"], 3.5)
		self.assertEqual(out["leave_taken_year"] - before["leave_taken_year"], 2 + 1)
		lwps = set(frappe.get_all("Leave Type", filters={"is_lwp": 1}, pluck="name"))
		self.assertEqual(
			out["leave_balance"],
			sum(flt(b["balance"]) for b in v1_leave.balances() if b["leave_type"] not in lwps),
		)
		self.assertGreater(out["leave_balance"], 0)
		self.assertEqual(out["announcements"], community.updates(0, ess.ANNOUNCEMENTS))
		self.assertLessEqual(len(out["announcements"]), 3)
		self.assertIsInstance(out["services"], dict)

	def test_ess_home_has_server_time(self):
		from datetime import datetime

		out = ess.home()
		self.assertIn("server_time", out)
		parsed = datetime.strptime(out["server_time"], "%Y-%m-%d %H:%M:%S")
		self.assertLess(abs((parsed - frappe.utils.now_datetime().replace(tzinfo=None)).total_seconds()), 60)

	def test_home_leave_straddling_the_year_counts_its_days_inside(self):
		start, _end = _leave_period(seed.COMPANY)
		before = ess.home()["leave_taken_year"]
		self._leave(add_days(start, -1), start, 2, "Approved", 1, "Sick Leave")
		self.assertEqual(ess.home()["leave_taken_year"] - before, 1)

	# --- helpers

	def _attendance(self, day, status, docstatus):
		frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.fatma,
				"attendance_date": day,
				"status": status,
				"docstatus": docstatus,
				"company": seed.COMPANY,
			}
		).db_insert()

	def _regularisation(self, day):
		frappe.get_doc(
			{
				"doctype": "Attendance Request",
				"employee": self.fatma,
				"from_date": day,
				"to_date": day,
				"reason": "Work From Home",
				"docstatus": 1,
				"company": seed.COMPANY,
			}
		).db_insert()

	def _leave(self, frm, to, days, status, docstatus, leave_type="Annual Leave"):
		frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.fatma,
				"leave_type": leave_type,
				"from_date": frm,
				"to_date": to,
				"total_leave_days": days,
				"status": status,
				"docstatus": docstatus,
				"company": seed.COMPANY,
			}
		).db_insert()

	@contextmanager
	def _salary_privacy(self):
		"""Salary Privacy Settings enabled, inside a web request (test_payslip's pattern)."""
		user = frappe.session.user
		frappe.set_user("Administrator")
		salary_privacy.ensure_setup()
		frappe.db.set_single_value(salary_privacy.SETTINGS, "enabled", 1)
		frappe.clear_cache(doctype=salary_privacy.SETTINGS)
		frappe.set_user(user)
		request = frappe._dict(path="/api/method/x", headers=Headers(), host=None, method="GET")
		try:
			with patch.object(frappe.local, "request", request, create=True):
				salary_privacy.clear_memo()
				self.assertTrue(salary_privacy.active())
				yield
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_single_value(salary_privacy.SETTINGS, "enabled", 0)
			frappe.clear_cache(doctype=salary_privacy.SETTINGS)
			salary_privacy.clear_memo()
			frappe.set_user(user)
