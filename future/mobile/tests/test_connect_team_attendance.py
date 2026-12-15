import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_datetime, getdate

from future.mobile.connect import team
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed
from future.mobile.tests.test_connect_team import (
	_emp,
	_holiday_list,
	_leave,
	_on_list,
	_submitted,
)

DAY_SHIFT = "Team Att Day"
NIGHT_SHIFT = "Team Att Night"
LEAVE_TYPE = "Team Att Leave"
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


def _holiday_list_range(name, start, end, off_days):
	if not frappe.db.exists("Holiday List", name):
		frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": name,
				"from_date": start,
				"to_date": end,
				"holidays": [{"holiday_date": d, "description": "Off", "weekly_off": 1} for d in off_days],
			}
		).insert(ignore_permissions=True)
	return name


class TestConnectTeamAttendance(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()
		_shift_type(DAY_SHIFT, "09:00:00", "17:00:00")
		_shift_type(NIGHT_SHIFT, "22:00:00", "06:00:00")
		if not frappe.db.exists("Leave Type", LEAVE_TYPE):
			frappe.get_doc(
				{"doctype": "Leave Type", "leave_type_name": LEAVE_TYPE, "include_holiday": 0}
			).insert(ignore_permissions=True)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for name in frappe.get_all("Shift Assignment", {"shift_type": ("like", "Team Att%")}, pluck="name"):
			frappe.db.set_value("Shift Assignment", name, "docstatus", 2)
			frappe.delete_doc("Shift Assignment", name, force=True, ignore_permissions=True)
		for name in frappe.get_all(
			"Holiday List Assignment", {"holiday_list": ("like", "Team Att HL%")}, pluck="name"
		):
			frappe.db.set_value("Holiday List Assignment", name, "docstatus", 2)
			frappe.delete_doc("Holiday List Assignment", name, force=True, ignore_permissions=True)
		for name in frappe.get_all("Holiday List", {"name": ("like", "Team Att HL%")}, pluck="name"):
			frappe.delete_doc("Holiday List", name, force=True, ignore_permissions=True)
		frappe.delete_doc("Leave Type", LEAVE_TYPE, force=True, ignore_permissions=True)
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
		self.assertEqual((r["first_in"], r["last_out"]), (f"{DAY} 09:05:00", f"{DAY} 17:05:00"))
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

	def test_single_punch_today_not_missing(self):
		e = self._emp("Today")
		_punch(e, f"{DAY} 09:00:00")
		self.assertIs(self._review(e, now=get_datetime(f"{DAY} 18:00:00"))["missing"], False)
		self.assertIs(self._review(e, now=get_datetime(f"{NEXT} 10:00:00"))["missing"], True)

	def test_night_shift_missing_waits_for_window_end(self):
		e = self._emp("NightMiss", shift=NIGHT_SHIFT)
		_punch(e, f"{DAY} 22:00:00")
		self.assertIs(self._review(e, now=get_datetime(f"{NEXT} 05:00:00"))["missing"], False)
		self.assertIs(self._review(e, now=get_datetime(f"{NEXT} 08:00:00"))["missing"], True)

	def test_no_shift_single_punch_missing(self):
		e = self._emp("NoShiftMiss", shift=None)
		_punch(e, f"{DAY} 09:00:00")
		r = self._review(e)
		self.assertIs(r["missing"], True)
		self.assertIsNone(r["late"])
		_punch(e, "2025-04-20 09:00:00")
		_punch(e, "2025-04-21 09:00:00")
		_punch(e, "2025-04-21 17:00:00", "OUT")
		frappe.set_user(self.mgr_user)
		row = next(r for r in team.attendance_month("2025-04", page_length=100) if r["employee"] == e)
		self.assertEqual((row["present"], row["missing"]), (1, 1))

	def test_single_punch_on_holiday_or_leave_not_missing(self):
		holiday = "2025-03-12"
		e = self._emp("HolPunch")
		_on_list(e, _holiday_list("Team Att HL Punch", holiday), holiday)
		_punch(e, f"{holiday} 09:00:00")
		self.assertIs(self._review(e, holiday)["missing"], False)
		x = self._emp("LeavePunch")
		_leave(x, DAY)
		_punch(x, f"{DAY} 09:00:00")
		self.assertIs(self._review(x)["missing"], False)

	def _leave_app(self, employee, start, end, **fields):
		return _submitted(
			frappe.get_doc(
				{
					"doctype": "Leave Application",
					"employee": employee,
					"leave_type": LEAVE_TYPE,
					"from_date": start,
					"to_date": end,
					"status": "Approved",
					"company": seed.COMPANY,
					**fields,
				}
			)
		)

	def _leave_days(self, employee, month="2025-05"):
		frappe.set_user(self.mgr_user)
		rows = team.attendance_month(month, page_length=100)
		return next(r for r in rows if r["employee"] == employee)["leave_days"]

	def test_leave_days_skip_weekend_when_not_included(self):
		e = self._emp("LeaveWk")
		hl = _holiday_list_range("Team Att HL Wk", "2025-05-01", "2025-05-31", ["2025-05-03", "2025-05-04"])
		_on_list(e, hl, "2025-05-01")
		self._leave_app(e, "2025-05-02", "2025-05-05")  # Fri to Mon over a weekend
		self.assertEqual(self._leave_days(e), 2)

	def test_leave_half_day_counts_half(self):
		e = self._emp("LeaveHalf")
		self._leave_app(e, "2025-05-12", "2025-05-12", half_day=1, half_day_date="2025-05-12")
		self.assertEqual(self._leave_days(e), 0.5)

	def test_overlapping_leaves_not_double_counted(self):
		e = self._emp("LeaveOverlap")
		self._leave_app(e, "2025-05-12", "2025-05-14")
		self._leave_app(e, "2025-05-13", "2025-05-15")
		self.assertEqual(self._leave_days(e), 4)

	def test_no_shift_flags_none(self):
		e = self._emp("NoShift", shift=None)
		_punch(e, f"{DAY} 09:30:00")
		_punch(e, f"{DAY} 18:00:00", "OUT")
		r = self._review(e)
		for key in ("late", "early", "hours_met", "shift"):
			self.assertIsNone(r[key], key)
		self.assertEqual((r["first_in"], r["last_out"]), (f"{DAY} 09:30:00", f"{DAY} 18:00:00"))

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
		self.assertEqual((r["first_in"], r["last_out"]), (f"{DAY} 21:58:00", f"{NEXT} 06:02:00"))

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
		_punch(e, "2025-04-08 09:00:00")  # missing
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
