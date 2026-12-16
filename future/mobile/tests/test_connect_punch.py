from datetime import date

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_datetime

from future.mobile.connect import home, punch
from future.mobile.tests import seed
from future.mobile.tests.test_connect_team import _emp
from future.mobile.tests.test_connect_team_attendance import _assign, _shift_type

DAY = date(2025, 3, 10)
NIGHT_SHIFT = "Punch Night"
LATER = get_datetime("2030-01-01 12:00:00")


def _punch(employee, stamp, log_type=None):
	frappe.get_doc(
		{"doctype": "Employee Checkin", "employee": employee, "time": stamp, "log_type": log_type}
	).db_insert()


class TestConnectPunch(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()
		_shift_type(NIGHT_SHIFT, "21:00:00", "06:00:00")

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for name in frappe.get_all("Shift Assignment", {"shift_type": NIGHT_SHIFT}, pluck="name"):
			frappe.db.set_value("Shift Assignment", name, "docstatus", 2)
			frappe.delete_doc("Shift Assignment", name, force=True, ignore_permissions=True)
		frappe.delete_doc("Shift Type", NIGHT_SHIFT, force=True, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")

	def _state(self, employee, day=DAY, now=LATER):
		return punch.punch_state([employee], day, now)[employee]

	def test_state_uses_latest_log_type(self):
		e = _emp("PunchA")
		_punch(e, "2025-03-10 09:00:00", "IN")
		_punch(e, "2025-03-10 13:00:00", "OUT")
		_punch(e, "2025-03-10 14:00:00", "IN")
		out = self._state(e)
		self.assertEqual(out["state"], "in")
		self.assertEqual(out["last_time"], "2025-03-10 14:00:00")
		self.assertEqual(out["first_in"], "2025-03-10 09:00:00")
		self.assertEqual(out["last_out"], "2025-03-10 13:00:00")

	def test_state_alternates_without_log_type(self):
		e = _emp("PunchB")
		for stamp in ("09:00:00", "13:00:00", "14:00:00"):
			_punch(e, f"2025-03-10 {stamp}")
		self.assertEqual(self._state(e)["state"], "in")
		_punch(e, "2025-03-10 18:00:00")
		self.assertEqual(self._state(e)["state"], "out")

	def test_two_ins_in_a_row(self):
		e = _emp("PunchC")
		_punch(e, "2025-03-10 09:00:00", "IN")
		_punch(e, "2025-03-10 09:05:00", "IN")
		out = self._state(e)
		self.assertEqual((out["state"], out["last_time"]), ("in", "2025-03-10 09:05:00"))
		self.assertEqual(out["first_in"], "2025-03-10 09:00:00")
		self.assertIsNone(out["last_out"])

	def test_night_shift_running_across_midnight(self):
		e = _emp("PunchD")
		_assign(e, NIGHT_SHIFT)
		_punch(e, "2025-03-09 22:00:00", "IN")
		now = get_datetime("2025-03-10 02:00:00")
		out = self._state(e, DAY, now)
		self.assertEqual((out["state"], out["last_time"]), ("in", "2025-03-09 22:00:00"))
		# after that window has closed, the day is a new shift with no punch yet
		self.assertIsNone(self._state(e, DAY, get_datetime("2025-03-10 12:00:00"))["state"])

	def test_no_punch_is_none(self):
		e = _emp("PunchE")
		self.assertEqual(
			self._state(e), {"state": None, "last_time": None, "first_in": None, "last_out": None}
		)
		self.assertEqual(punch.punch_state([], DAY), {})

	def test_one_query_for_all_employees(self):
		names = [_emp(f"PunchQ{i}") for i in range(10)]
		punch.punch_state(names, DAY, LATER)  # warm the meta caches
		# 8 = shift assignments, default shifts, shift types, check-ins, plus the framework's own
		# per-call lookups; it must not grow with the number of employees
		with self.assertQueryCount(8):
			punch.punch_state(names, DAY, LATER)

	def test_home_status_after_lunch_return_is_in(self):
		e = _emp("PunchF")
		self.assertEqual(home._today_punch(e, DAY)["status"], "Not punched")
		_punch(e, "2025-03-10 09:00:00", "IN")
		_punch(e, "2025-03-10 13:00:00", "OUT")
		self.assertEqual(home._today_punch(e, DAY)["status"], "Out")
		_punch(e, "2025-03-10 14:00:00", "IN")
		out = home._today_punch(e, DAY)
		self.assertEqual(out["status"], "In")
		self.assertEqual(out["in"], "2025-03-10 09:00:00")
		self.assertIsNone(out["out"])
		self.assertIsNone(out["hours"])

	def test_home_finished_day_keeps_out_and_hours(self):
		e = _emp("PunchG")
		_punch(e, "2025-03-10 09:00:00", "IN")
		_punch(e, "2025-03-10 17:30:00", "OUT")
		self.assertEqual(
			home._today_punch(e, DAY),
			{"in": "2025-03-10 09:00:00", "out": "2025-03-10 17:30:00", "hours": 8.5, "status": "Out"},
		)
