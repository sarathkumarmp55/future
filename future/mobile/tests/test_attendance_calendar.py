import re

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_months, get_first_day, getdate, nowdate

from future.mobile.api.v1 import attendance, checkin
from future.mobile.tests.seed import COMPANY, SEED_ATTENDANCE_PATTERN, run

EMPLOYEE_USER = "fatma@alnoor.test"
MANAGER_USER = "salim@alnoor.test"
DATETIME_RE = r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"


class TestAttendanceCalendar(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.month = cls.seed["attendance_month"]
		cls.holiday = frappe.db.get_value(
			"Holiday",
			{
				"parent": frappe.db.get_value("Company", COMPANY, "default_holiday_list"),
				"description": "National Day",
			},
			"holiday_date",
		)

	def setUp(self):
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"

	def _days(self, month=None):
		result = attendance.calendar(month)
		return result, {d["date"]: d for d in result["days"]}

	def test_calendar_seeded_month(self):
		result, _by_date = self._days(self.month)
		self.assertEqual(result["month"], self.month)
		days = result["days"]
		first = getdate(f"{self.month}-01")
		self.assertEqual(days[0]["date"], first.isoformat())
		self.assertEqual(days[-1]["date"], frappe.utils.get_last_day(first).isoformat())
		self.assertEqual(len(days), len({d["date"] for d in days}))
		for d in days:
			if getdate(d["date"]).weekday() in (4, 5):
				self.assertEqual(d["status"], "weekly_off")
				self.assertIsNone(d["holiday"])
		worked = [d for d in days if d["status"] not in ("weekly_off", "holiday")]
		self.assertEqual(
			[d["status"] for d in worked[:6]],
			["present", "present", "absent", "half_day", "work_from_home", "on_leave"],
		)
		self.assertEqual(len(SEED_ATTENDANCE_PATTERN), 6)
		self.assertEqual(
			result["counts"],
			{
				"present": len(worked) - 4,
				"absent": 1,
				"half_day": 1,
				"work_from_home": 1,
				"on_leave": 1,
			},
		)

	def test_calendar_holiday_description(self):
		month = getdate(self.holiday).strftime("%Y-%m")
		_result, by_date = self._days(month)
		day = by_date[getdate(self.holiday).isoformat()]
		self.assertEqual(day["status"], "holiday")
		self.assertEqual(day["holiday"], "National Day")

	def test_calendar_attendance_beats_holiday(self):
		employee = self.seed["employee"]
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": employee,
				"company": COMPANY,
				"attendance_date": self.holiday,
				"status": "Present",
			}
		)
		doc.insert(ignore_permissions=True)
		doc.submit()
		try:
			frappe.set_user(EMPLOYEE_USER)
			_result, by_date = self._days(getdate(self.holiday).strftime("%Y-%m"))
			self.assertEqual(by_date[getdate(self.holiday).isoformat()]["status"], "present")
		finally:
			frappe.set_user("Administrator")
			doc.reload()
			doc.cancel()
			frappe.delete_doc("Attendance", doc.name, force=True)

	def test_calendar_ignores_cancelled_attendance(self):
		employee = self.seed["employee"]
		_result, by_date = self._days(self.month)  # as the employee (setUp)
		frappe.set_user("Administrator")
		target = next(d for d in by_date.values() if d["status"] == "present")["date"]
		name = frappe.db.get_value(
			"Attendance", {"employee": employee, "attendance_date": target, "docstatus": 1}
		)
		doc = frappe.get_doc("Attendance", name)
		doc.cancel()
		try:
			frappe.set_user(EMPLOYEE_USER)
			_result, by_date = self._days(self.month)
			self.assertIsNone(by_date[target]["status"])
		finally:
			frappe.set_user("Administrator")
			frappe.db.rollback()

	def test_calendar_default_is_site_month(self):
		result = attendance.calendar()
		self.assertEqual(result["month"], nowdate()[:7])
		self.assertEqual(result["today"], nowdate())
		self.assertEqual(attendance.calendar(None)["month"], nowdate()[:7])
		self.assertEqual(
			result["max_month"], get_first_day(add_months(getdate(nowdate()), 12)).strftime("%Y-%m")
		)

	def test_calendar_bad_and_out_of_range_month(self):
		result = attendance.calendar()
		before = add_months(getdate(f"{result['min_month']}-01"), -1).strftime("%Y-%m")
		after = add_months(getdate(f"{result['max_month']}-01"), 1).strftime("%Y-%m")
		self.assertEqual(attendance.calendar(result["min_month"])["month"], result["min_month"])
		self.assertEqual(attendance.calendar(result["max_month"])["month"], result["max_month"])
		for lang, invalid, outside in (
			("en", "Invalid month.", "This month is outside your attendance history."),
			("ar", "شهر غير صالح.", "هذا الشهر خارج سجل حضورك."),
		):
			frappe.local.lang = lang
			# A trailing newline, and Arabic-Indic digits (which \d and int() accept).
			for bad in (
				"2026-13",
				"x",
				"2026-1",
				"2026-00",
				"2026-10\n",
				"\u0662\u0660\u0662\u0666-\u0661\u0660",
			):
				with self.assertRaisesRegex(frappe.ValidationError, re.escape(invalid)):
					attendance.calendar(bad)
			for out in (before, after):
				with self.assertRaisesRegex(frappe.ValidationError, re.escape(outside)):
					attendance.calendar(out)

	def test_checkin_list_today_own_only(self):
		employee = self.seed["employee"]
		manager = self.seed["manager"]
		frappe.set_user("Administrator")
		frappe.db.delete("Employee Checkin", {"employee": ("in", [employee, manager])})
		today = getdate(nowdate())
		other = "2026-01-05" if str(today) != "2026-01-05" else "2026-01-06"

		def log(emp, log_type, time):
			frappe.get_doc(
				{
					"doctype": "Employee Checkin",
					"employee": emp,
					"log_type": log_type,
					"time": time,
					"latitude": 23.5880,
					"longitude": 58.3829,
				}
			).insert(ignore_permissions=True)

		log(employee, "OUT", f"{today} 17:00:00")
		log(employee, "IN", f"{today} 08:00:00")
		log(manager, "IN", f"{today} 09:00:00")
		log(employee, "IN", f"{other} 07:30:15")
		try:
			frappe.set_user(EMPLOYEE_USER)
			rows = checkin.list()
			self.assertEqual([r["log_type"] for r in rows], ["IN", "OUT"])
			self.assertEqual(rows[0]["time"], f"{today} 08:00:00")
			for r in rows:
				self.assertRegex(r["time"], DATETIME_RE)
				self.assertTrue(r["name"])
			self.assertEqual(checkin.list(str(today)), rows)
			rows = checkin.list(other)
			self.assertEqual([(r["log_type"], r["time"]) for r in rows], [("IN", f"{other} 07:30:15")])
			# "bad" is unreadable; frappe's getdate reads the other two as no date at all (None).
			for bad in ("bad", "0000-00-00", "0001-01-01"):
				with self.assertRaisesRegex(frappe.ValidationError, "^Invalid date.$"):
					checkin.list(bad)
			frappe.local.lang = "ar"
			with self.assertRaisesRegex(frappe.ValidationError, "تاريخ غير صالح."):
				checkin.list("bad")
		finally:
			frappe.set_user("Administrator")
			frappe.db.delete("Employee Checkin", {"employee": ("in", [employee, manager])})

	def test_no_employee(self):
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.PermissionError):
			attendance.calendar()
		with self.assertRaises(frappe.PermissionError):
			checkin.list()
