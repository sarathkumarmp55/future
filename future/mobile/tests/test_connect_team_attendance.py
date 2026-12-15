import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_datetime, getdate

from future.mobile.connect import team
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed
from future.mobile.tests.test_connect_team import _emp, _leave, _submitted

DAY_SHIFT = "Team Att Day"
NIGHT_SHIFT = "Team Att Night"
DAY = "2025-03-10"
NEXT = "2025-03-11"
LATER = get_datetime("2030-01-01 12:00:00")


def _shift_type(name, start, end):
	if not frappe.db.exists("Shift Type", name):
		frappe.get_doc(
			{
				"doctype": "Shift Type",
				"name": name,
				"start_time": start,
				"end_time": end,
				"late_entry_grace_period": 10,
				"early_exit_grace_period": 10,
				"begin_check_in_before_shift_start_time": 60,
				"allow_check_out_after_shift_end_time": 60,
			}
		).insert(ignore_permissions=True)
	return name


def _assign(employee, shift_type, start="2025-01-01"):
	return _submitted(
		frappe.get_doc(
			{
				"doctype": "Shift Assignment",
				"employee": employee,
				"shift_type": shift_type,
				"start_date": start,
				"status": "Active",
				"company": seed.COMPANY,
			}
		)
	)


def _punch(employee, stamp, log_type="IN"):
	doc = frappe.get_doc(
		{"doctype": "Employee Checkin", "employee": employee, "time": stamp, "log_type": log_type}
	)
	doc.flags.ignore_validate = True
	doc.insert(ignore_permissions=True)


class TestConnectTeamAttendance(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()
		_shift_type(DAY_SHIFT, "09:00:00", "17:00:00")
		_shift_type(NIGHT_SHIFT, "22:00:00", "06:00:00")

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for name in frappe.get_all("Shift Assignment", {"shift_type": ("like", "Team Att%")}, pluck="name"):
			frappe.db.set_value("Shift Assignment", name, "docstatus", 2)
			frappe.delete_doc("Shift Assignment", name, force=True, ignore_permissions=True)
		for name in (DAY_SHIFT, NIGHT_SHIFT):
			frappe.delete_doc("Shift Type", name, force=True, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Future Connect Settings", "team_hr_sees_all", 1)
		clear_settings_cache()
		self.mgr = self.seed["manager"]
		self.mgr_user = self.seed["manager_user"]

	def tearDown(self):
		frappe.set_user("Administrator")
		clear_settings_cache()

	def _emp(self, first, shift=DAY_SHIFT, **fields):
		employee = _emp(first, reports_to=self.mgr, **fields)
		if shift:
			_assign(employee, shift)
		return employee

	def _review(self, employee, day=DAY, now=LATER):
		return team.review_day([employee], getdate(day), now)[employee]

	def test_on_time_full_day(self):
		e = self._emp("OnTime")
		_punch(e, f"{DAY} 09:05:00")
		_punch(e, f"{DAY} 17:05:00", "OUT")
		r = self._review(e)
		self.assertEqual((r["first_in"], r["last_out"]), ("09:05", "17:05"))
		self.assertEqual(r["hours"], 8.0)
		self.assertIs(r["late"], False)
		self.assertIs(r["early"], False)
		self.assertIs(r["hours_met"], True)
		self.assertIs(r["missing"], False)
		self.assertEqual(r["shift"], DAY_SHIFT)

	def test_late_and_early(self):
		e = self._emp("LateEarly")
		_punch(e, f"{DAY} 09:11:00")
		_punch(e, f"{DAY} 16:49:00", "OUT")
		r = self._review(e)
		self.assertIs(r["late"], True)
		self.assertIs(r["early"], True)
		self.assertIs(r["hours_met"], False)

	def test_missing_punch_past_day(self):
		e = self._emp("Missing")
		_punch(e, f"{DAY} 09:00:00")
		self.assertIs(self._review(e)["missing"], True)
		# the same single punch, while the shift is still running
		self.assertIs(self._review(e, now=get_datetime("2025-03-10 12:00:00"))["missing"], False)
		self.assertIs(self._review(e)["hours"], None)

	def test_no_shift_flags_none(self):
		e = self._emp("NoShift", shift=None)
		_punch(e, f"{DAY} 09:30:00")
		_punch(e, f"{DAY} 18:00:00", "OUT")
		r = self._review(e)
		for key in ("late", "early", "hours_met", "shift"):
			self.assertIsNone(r[key], key)
		self.assertEqual((r["first_in"], r["last_out"]), ("09:30", "18:00"))

	def test_default_shift_used_without_assignment(self):
		e = self._emp("DefShift", shift=None, default_shift=DAY_SHIFT)
		self.assertEqual(self._review(e)["shift"], DAY_SHIFT)

	def test_night_shift_hours(self):
		e = self._emp("Night", shift=NIGHT_SHIFT)
		_punch(e, f"{DAY} 21:58:00")
		_punch(e, f"{NEXT} 06:02:00", "OUT")
		r = self._review(e)
		self.assertEqual(r["hours"], 8.07)
		self.assertIs(r["missing"], False)
		self.assertIs(r["late"], False)
		self.assertIs(r["early"], False)
		self.assertEqual((r["first_in"], r["last_out"]), ("21:58", "06:02"))

	def test_attendance_lists_members_without_punch(self):
		e = self._emp("NoPunch")
		frappe.set_user(self.mgr_user)
		rows = {r["employee"]: r for r in team.attendance(DAY, page_length=100)}
		self.assertIn(e, rows)
		self.assertIsNone(rows[e]["first_in"])
		self.assertEqual(rows[e]["today_status"], "not_punched")
		for key in ("employee", "name", "today_status", "first_in", "last_out", "hours", "shift"):
			self.assertIn(key, rows[e])

	def test_month_summary(self):
		e = self._emp("Month")
		days = ["2025-04-01", "2025-04-02", "2025-04-03"]
		_punch(e, f"{days[0]} 09:00:00")
		_punch(e, f"{days[0]} 17:00:00", "OUT")
		_punch(e, f"{days[1]} 09:30:00")  # late
		_punch(e, f"{days[1]} 17:00:00", "OUT")
		_punch(e, f"{days[2]} 09:00:00")
		_punch(e, f"{days[2]} 16:00:00", "OUT")  # early
		_punch(e, "2025-04-04 09:00:00")  # missing
		_leave(e, "2025-04-07")
		frappe.set_user(self.mgr_user)
		row = next(r for r in team.attendance_month("2025-04", page_length=100) if r["employee"] == e)
		self.assertEqual(
			{k: row[k] for k in ("present", "late", "early", "missing", "leave_days")},
			{"present": 3, "late": 1, "early": 1, "missing": 1, "leave_days": 1},
		)

	def test_attendance_query_bound(self):
		for i in range(40):
			self._emp(f"Bulk{i}")
		frappe.set_user(self.mgr_user)
		team.attendance(DAY)  # warm the meta and settings caches: count the steady state
		with self.assertQueryCount(30):
			out = team.attendance(DAY)
		self.assertEqual(len(out), 30)

	def test_attendance_only_team_members(self):
		outsider = _emp("Outsider")
		_assign(outsider, DAY_SHIFT)
		frappe.set_user(self.mgr_user)
		self.assertNotIn(outsider, [r["employee"] for r in team.attendance(DAY, page_length=100)])
		self.assertNotIn(outsider, [r["employee"] for r in team.attendance_month("2025-04", page_length=100)])

	def test_bad_month_rejected(self):
		frappe.set_user(self.mgr_user)
		with self.assertRaises(frappe.ValidationError):
			team.attendance_month("April")
