from datetime import date
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from future.hr.consultant import policy
from future.mobile.api.v1 import leave
from future.mobile.connect import calendar as cal
from future.mobile.connect import codes, home
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

SETTINGS = "Future Connect Settings"
KEYS = ("cl_leave_type", "sl_leave_type", "comp_off_leave_type", "regularisation_max_per_month")
TODAY = "2026-12-13"
MONTH = "2026-12"


def d(day: int) -> str:
	return f"2026-12-{day:02d}"


class TestConnectCalendar(seed.RestoreConnectSettings, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()

	def setUp(self):
		frappe.set_user("Administrator")
		self.employee = frappe.db.get_value("Employee", {"user_id": seed.EMPLOYEE_USER}, "name")
		self.saved = {k: frappe.db.get_single_value(SETTINGS, k) for k in KEYS}
		self.saved_emp = frappe.db.get_value(
			"Employee", self.employee, ["date_of_joining", "relieving_date"], as_dict=True
		)
		frappe.db.set_single_value(
			SETTINGS,
			{
				"cl_leave_type": "Annual Leave",
				"sl_leave_type": "Sick Leave",
				"regularisation_max_per_month": 3,
			},
		)
		clear_settings_cache()
		frappe.db.set_value(
			"Employee", self.employee, {"date_of_joining": "2020-05-05", "relieving_date": None}
		)
		self._clean()
		self.holidays = {}
		self.patcher = patch.object(cal, "_holidays", lambda *a: self.holidays)
		self.patcher.start()
		self.nowdates = [patch.object(m, "nowdate", lambda: TODAY) for m in (cal, home)]
		for p in self.nowdates:
			p.start()
		frappe.set_user(seed.EMPLOYEE_USER)

	def tearDown(self):
		for p in self.nowdates:
			p.stop()
		self.patcher.stop()
		frappe.set_user("Administrator")
		self._clean()
		frappe.db.set_single_value(SETTINGS, self.saved)
		frappe.db.set_value("Employee", self.employee, dict(self.saved_emp))
		clear_settings_cache()

	def _clean(self):
		for dt in ("Attendance", "Leave Application", "Attendance Request", "Employee Checkin"):
			frappe.db.delete(dt, {"employee": self.employee})

	def _leave(
		self, frm, to, leave_type="Annual Leave", status="Approved", docstatus=1, half=0, half_date=None
	):
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee,
				"leave_type": leave_type,
				"from_date": frm,
				"to_date": to,
				"status": status,
				"half_day": half,
				"half_day_date": half_date,
				"docstatus": docstatus,
				"company": seed.COMPANY,
			}
		)
		doc.db_insert()

	def _att(self, day, status, leave_type=None):
		frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": day,
				"status": status,
				"leave_type": leave_type,
				"docstatus": 1,
				"company": seed.COMPANY,
			}
		).db_insert()

	def _request(self, frm, to, reason="On Duty", docstatus=1, rejected=0, why=None):
		frappe.get_doc(
			{
				"doctype": "Attendance Request",
				"employee": self.employee,
				"from_date": frm,
				"to_date": to,
				"reason": reason,
				"docstatus": docstatus,
				"hr_api_rejected": rejected,
				"custom_regularisation_reason": why,
				"company": seed.COMPANY,
			}
		).db_insert()

	def _days(self):
		out = cal.month(MONTH)
		return out, {x["date"]: x for x in out["days"]}

	def test_leave_beats_attendance(self):
		self._att(d(2), "Absent")
		self._leave(d(2), d(2))
		_, by = self._days()
		self.assertEqual(by[d(2)]["code"], "AL")

	def test_holiday_beats_absent(self):
		self._att(d(3), "Absent")
		self._att(d(4), "Present")
		self.holidays = {date(2026, 12, 3): ("Day", False), date(2026, 12, 4): ("", True)}
		_, by = self._days()
		self.assertEqual(by[d(3)]["code"], "H")
		self.assertEqual(by[d(4)]["code"], "WO")

	def test_attendance_codes_and_regularisation(self):
		self._att(d(1), "Present")
		self._att(d(2), "Absent")
		self._att(d(3), "Work From Home")
		self._att(d(4), "On Leave", "Sick Leave")
		self._request(d(5), d(5), "On Duty")
		self._request(d(6), d(6), "Work From Home")
		self._request(d(1), d(1), "On Duty")  # attendance beats it
		_, by = self._days()
		self.assertEqual([by[d(i)]["code"] for i in range(1, 7)], ["PR", "AB", "PR", "SL", "OD", "RG"])
		self.assertIsNone(by[d(20)]["code"])

	def test_half_day_split(self):
		self._att(d(2), "Half Day", "Sick Leave")
		self._leave(d(3), d(3), half=1, half_date=d(3))
		_, by = self._days()
		self.assertEqual((by[d(2)]["code"], by[d(2)]["half_code"]), ("SL", "PR"))
		self.assertEqual((by[d(3)]["code"], by[d(3)]["half_code"]), ("AL", "PR"))

	def test_pending_marked_not_coded(self):
		self._att(d(2), "Absent")
		self._leave(d(2), d(3), status="Open", docstatus=0)
		self._request(d(4), d(4), docstatus=0)
		self._leave(d(5), d(5), status="Rejected", docstatus=0)
		_, by = self._days()
		self.assertEqual((by[d(2)]["code"], by[d(2)]["pending"]), ("AB", True))
		self.assertEqual((by[d(3)]["code"], by[d(3)]["pending"]), (None, True))
		self.assertEqual((by[d(4)]["code"], by[d(4)]["pending"]), (None, True))
		self.assertFalse(by[d(5)]["pending"])

	def test_joining_and_relieving_blank(self):
		frappe.db.set_value("Employee", self.employee, {"date_of_joining": d(3), "relieving_date": d(8)})
		self._att(d(2), "Present")
		self._att(d(9), "Present")
		self._att(d(4), "Present")
		_, by = self._days()
		self.assertIsNone(by[d(2)]["code"])
		self.assertIsNone(by[d(9)]["code"])
		self.assertEqual(by[d(4)]["code"], "PR")

	def test_month_has_legend(self):
		out, _ = self._days()
		self.assertEqual(out["legend"], codes.legend())
		self.assertTrue(out["legend"])

	def test_lwp_and_other_types(self):
		frappe.db.set_value("Leave Type", "Sick Leave", "is_lwp", 1)
		try:
			self._leave(d(2), d(2), "Sick Leave")
			_, by = self._days()
			self.assertEqual(by[d(2)]["code"], "LOP")
			self.assertNotEqual(cal.leave_code("Other", set()), "LV")
		finally:
			frappe.db.set_value("Leave Type", "Sick Leave", "is_lwp", 0)

	def test_leave_over_week_off_follows_include_holiday(self):
		self._leave(d(7), d(13))  # Monday to Sunday
		self.holidays = {date(2026, 12, 13): ("", True)}
		original = frappe.db.get_value("Leave Type", "Annual Leave", "include_holiday")
		try:
			frappe.db.set_value("Leave Type", "Annual Leave", "include_holiday", 0)
			out, by = self._days()
			self.assertEqual(by[d(13)]["code"], "WO")
			self.assertEqual((out["summary"]["leave"], out["summary"]["week_off"]), (6, 1))
			frappe.db.set_value("Leave Type", "Annual Leave", "include_holiday", 1)
			out, by = self._days()
			self.assertEqual(by[d(13)]["code"], "AL")
			self.assertEqual((out["summary"]["leave"], out["summary"]["week_off"]), (7, 0))
		finally:
			frappe.db.set_value("Leave Type", "Annual Leave", "include_holiday", original)

	def test_half_day_without_leave_type_is_absence(self):
		self._att(d(2), "Half Day")
		out, by = self._days()
		self.assertEqual((by[d(2)]["code"], by[d(2)]["half_code"]), ("AB", "PR"))
		self.assertEqual((out["summary"]["absent"], out["summary"]["present"]), (0.5, 0.5))

	def test_summary_counts(self):
		self._att(d(1), "Present")
		self._att(d(2), "Absent")
		self._att(d(3), "Half Day", "Annual Leave")
		self._leave(d(4), d(5))
		self._request(d(6), d(6))
		self._att(d(7), "Present")
		self.holidays = {date(2026, 12, 7): ("", True), date(2026, 12, 8): ("X", False)}
		out, _ = self._days()
		s = out["summary"]
		self.assertEqual(
			s,
			{"present": 1.5, "absent": 1, "leave": 2.5, "od": 1, "lop": 0, "week_off": 1, "holiday": 1},
		)

	def test_regularisation_reason_decides_rg_and_od_and_the_balance(self):
		"""A request with a reason is RG and counts toward the limit when its reason does, else OD."""
		self._request(d(2), d(2), why="Missed Punch (IN / OUT)")
		self._request(d(3), d(3), why="Inter-Branch Visit")
		_, by = self._days()
		self.assertEqual([by[d(2)]["code"], by[d(3)]["code"]], ["RG", "OD"])
		self.assertEqual(home.bootstrap()["regularisations_left"], 2)

	def test_bootstrap_shape(self):
		# comp-off is a type this employee has no allocation for, so no expiry whatever the site holds
		frappe.set_user("Administrator")
		allocated_types = set(
			frappe.get_all(
				"Leave Allocation", {"employee": self.employee, "docstatus": 1}, pluck="leave_type"
			)
		)
		spare = frappe.get_all(
			"Leave Type",
			{"is_lwp": 0, "name": ("not in", list(allocated_types) or [""])},
			pluck="name",
			limit=1,
		)
		frappe.db.set_single_value(SETTINGS, "comp_off_leave_type", spare[0] if spare else "")
		clear_settings_cache()
		frappe.set_user(seed.EMPLOYEE_USER)
		out = home.bootstrap()
		for key in (
			"employee",
			"today_punch",
			"balances",
			"comp_off_expiry",
			"regularisations_left",
			"slider",
			"celebrations_counts",
			"updates_preview",
			"unread_notifications",
			"approvals_pending",
			"pending_policies",
		):
			self.assertIn(key, out)
		self.assertEqual(
			out["today_punch"], {"in": None, "out": None, "hours": None, "status": "Not punched"}
		)
		allocated = {b["leave_type"] for b in leave.balances()}
		self.assertTrue(allocated)
		self.assertEqual(set(out["balances"]), {codes.code_for(t, set()) for t in allocated})
		self.assertEqual(set(out["balance_labels"]), set(out["balances"]))
		self.assertNotIn("LV", out["balances"])
		self.assertEqual(out["regularisations_left"], 3)
		self.assertEqual(set(out["celebrations_counts"]), {"birthdays", "anniversaries", "new_joiners"})
		self.assertIsNone(out["comp_off_expiry"])

	def _as_consultant(self):
		before = frappe.db.get_value("Employee", self.employee, "custom_payroll_group")
		frappe.db.set_single_value("Future HR Settings", "consultant_payroll_group", "Consultant")
		frappe.db.set_value("Employee", self.employee, "custom_payroll_group", "Consultant")
		self.addCleanup(frappe.db.set_value, "Employee", self.employee, "custom_payroll_group", before)

	def test_bootstrap_staff_balances_by_code(self):
		out = home.bootstrap()
		self.assertFalse(out["is_consultant"])
		self.assertIsNone(out["mco"])
		code = codes.code_for("Annual Leave", set())
		self.assertEqual(code, "AL")
		allocated = {b["leave_type"]: b["balance"] for b in leave.balances()}
		self.assertIn("Annual Leave", allocated)
		self.assertEqual(out["balances"][code], allocated["Annual Leave"])
		self.assertEqual(out["balance_labels"][code], "Annual Leave")

	def test_bootstrap_consultant_has_mco_no_balances(self):
		self._as_consultant()
		out = home.bootstrap()
		self.assertTrue(out["is_consultant"])
		self.assertEqual(out["balances"], {})
		self.assertEqual(set(out["mco"]), {"available", "carry_in", "per_month", "off_days"})
		expected = policy.mco_balance(self.employee, TODAY)
		self.assertEqual(out["mco"]["available"], expected["available"])

	def _forget_singles(self, fields):
		for field in fields:
			frappe.db.delete("Singles", {"doctype": SETTINGS, "field": field})
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		clear_settings_cache()

	def test_bootstrap_dashboard_flags_default_off(self):
		fields = ("show_regularisation_balance", "show_comp_off_on_dashboard")
		self.addCleanup(self._forget_singles, fields)
		self._forget_singles(fields)  # as on a site that never set them: the doctype default applies
		out = home.bootstrap()
		self.assertIs(out["show_regularisation_balance"], False)
		self.assertIs(out["show_comp_off_on_dashboard"], False)
		frappe.db.set_single_value(
			SETTINGS, {"show_regularisation_balance": 1, "show_comp_off_on_dashboard": 1}
		)
		clear_settings_cache()
		out = home.bootstrap()
		self.assertIs(out["show_regularisation_balance"], True)
		self.assertIs(out["show_comp_off_on_dashboard"], True)

	def _punch(self, time, log_type=None):
		frappe.get_doc(
			{"doctype": "Employee Checkin", "employee": self.employee, "time": time, "log_type": log_type}
		).db_insert()

	def test_today_punch_and_regularisations(self):
		self._punch(f"{TODAY} 08:30:00")
		self.assertEqual(home.bootstrap()["today_punch"]["status"], "In")
		self._punch(f"{TODAY} 17:00:00")
		self._request(d(2), d(2), "Work From Home")
		self._request(d(3), d(3), docstatus=2)
		self._request(d(4), d(4), rejected=1)
		self._request(d(6), d(6), "On Duty")
		out = home.bootstrap()
		self.assertEqual(
			out["today_punch"],
			{"in": f"{TODAY} 08:30:00", "out": f"{TODAY} 17:00:00", "hours": 8.5, "status": "Out"},
		)
		self.assertEqual(out["regularisations_left"], 2)
