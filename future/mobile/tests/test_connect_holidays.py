import frappe
from frappe.utils import add_days, getdate, today

from future.hr.performance.tests.utils import PerformanceTestCase
from future.mobile.connect import context, ess, holidays, home

SETTINGS = "Future Connect Settings"
PREFIX = "Holtest"
COMPANY = "Best Test"  # no company-level Holiday List Assignment, so only the employee's own count


def days(n):
	return str(add_days(today(), n))


class TestConnectHolidays(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self.user = self._user("Holstaff")
		self.emp = self._emp("Holstaff", self.user, company=COMPANY)
		self.lists = []
		self._flag_before = frappe.db.get_single_value(SETTINGS, "holidays_enabled")
		self.set_flag(1)
		self.addCleanup(self._clean)

	def _clean(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		for name in frappe.get_all(
			"Holiday List Assignment",
			{"assigned_to": ("in", self.employees)},
			pluck="name",
		):
			frappe.db.delete("Holiday List Assignment", {"name": name})
		for name in self.lists:
			frappe.db.delete("Holiday", {"parent": name})
			frappe.db.delete("Holiday List", {"name": name})
		frappe.db.set_single_value(SETTINGS, "holidays_enabled", self._flag_before)
		self.set_flag(self._flag_before)
		frappe.db.commit()

	def set_flag(self, value):
		frappe.db.set_single_value(SETTINGS, "holidays_enabled", value)
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		context.clear_settings_cache()

	def holiday_list(self, name, start, end, rows):
		"""rows: (offset, description[, weekly_off[, half day]])"""
		doc = frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": f"{PREFIX} {name}",
				"from_date": start,
				"to_date": end,
				"holidays": [
					{
						"holiday_date": days(row[0]),
						"description": row[1],
						"weekly_off": row[2] if len(row) > 2 else 0,
						"is_half_day": row[3] if len(row) > 3 else 0,
					}
					for row in rows
				],
			}
		).insert(ignore_permissions=True)
		self.lists.append(doc.name)
		return doc.name

	def assign(self, holiday_list, from_date):
		frappe.get_doc(
			{
				"doctype": "Holiday List Assignment",
				"applicable_for": "Employee",
				"assigned_to": self.emp,
				"holiday_list": holiday_list,
				"from_date": from_date,
			}
		).insert(ignore_permissions=True).submit()

	def call(self, period=None):
		frappe.set_user(self.user)
		try:
			return holidays.list(period) if period else holidays.list()
		finally:
			frappe.set_user("Administrator")

	def two_lists(self):
		first = self.holiday_list(
			"A",
			days(-100),
			days(100),
			[
				(-50, "Past A"),
				(10, "Soon A"),
				(30, "After switch A"),
			],  # +30 is after B starts
		)
		second = self.holiday_list(
			"B",
			days(-100),
			days(200),
			[(15, "Before switch B"), (40, "Later B")],  # +15 is before B starts
		)
		self.assign(first, days(-100))
		self.assign(second, days(20))
		return first, second

	def test_lists_own_holidays_without_week_offs(self):
		name = self.holiday_list(
			"Own",
			days(-30),
			days(300),
			[(-10, "Founders Day"), (3, "Sunday", 1), (5, "Foundation Day", 0, 1)],
		)
		self.assign(name, days(-30))
		out = self.call()
		self.assertEqual(len(out["periods"]), 1)
		period = out["periods"][0]
		self.assertEqual(period["holiday_list"], name)
		self.assertEqual(period["key"], f"{name}|{days(-30)}|{days(300)}")
		self.assertTrue(period["current"])
		self.assertEqual(period["from_date"], days(-30))
		self.assertEqual(period["to_date"], days(300))
		self.assertEqual(out["period"], period["key"])
		self.assertEqual(
			[h["description"] for h in out["holidays"]],
			["Founders Day", "Foundation Day"],
		)
		first, second = out["holidays"]
		self.assertEqual(first["date"], days(-10))
		self.assertEqual(first["weekday"], getdate(days(-10)).strftime("%A"))
		self.assertTrue(first["is_past"])
		self.assertFalse(first["is_half_day"])
		self.assertFalse(second["is_past"])
		self.assertTrue(second["is_half_day"])
		self.assertEqual(out["next_holiday"]["description"], "Foundation Day")
		self.assertEqual(out["next_holiday"]["days_to"], 5)
		self.assertRegex(out["server_time"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

	def test_two_assignments_give_two_periods(self):
		first, second = self.two_lists()
		out = self.call()
		self.assertEqual([p["holiday_list"] for p in out["periods"]], [first, second])
		self.assertEqual([p["current"] for p in out["periods"]], [True, False])
		self.assertEqual(out["periods"][0]["to_date"], days(19))
		self.assertEqual(out["periods"][1]["from_date"], days(20))
		# the default period is the one holding today, with only its own range's holidays
		self.assertEqual(out["period"], out["periods"][0]["key"])
		self.assertEqual([h["description"] for h in out["holidays"]], ["Past A", "Soon A"])
		later = self.call(out["periods"][1]["key"])
		self.assertEqual(later["period"], out["periods"][1]["key"])
		self.assertEqual([h["description"] for h in later["holidays"]], ["Later B"])

	def test_default_period_is_latest_started(self):
		# today is in no period: A ended, B started before today but ended, C is in the future
		a = self.holiday_list("LsA", days(-100), days(-60), [(-70, "Old A")])
		b = self.holiday_list("LsB", days(-50), days(-10), [(-20, "Old B")])
		c = self.holiday_list("LsC", days(10), days(90), [(20, "Future C")])
		self.assign(a, days(-100))
		self.assign(b, days(-50))
		self.assign(c, days(10))
		out = self.call()
		self.assertEqual([p["holiday_list"] for p in out["periods"]], [a, b, c])
		self.assertEqual(out["period"], out["periods"][1]["key"])
		self.assertEqual([h["description"] for h in out["holidays"]], ["Old B"])

	def test_default_period_first_future_when_none_started(self):
		c = self.holiday_list("LsF", days(10), days(90), [(20, "Future F")])
		self.assign(c, days(10))
		out = self.call()
		self.assertEqual(out["period"], out["periods"][0]["key"])

	def test_no_window_stub_period(self):
		# a list that ended long ago, starting before the lookback window: its clipped stub is dropped
		old = self.holiday_list("Stub", days(-500), days(-300), [(-310, "Ancient")])
		cur = self.holiday_list("StubCur", days(-30), days(100), [(5, "Now")])
		self.assign(old, days(-500))
		self.assign(cur, days(-30))
		out = self.call()
		self.assertEqual([p["holiday_list"] for p in out["periods"]], [cur])
		self.assertNotIn(days(-365), [p["from_date"] for p in out["periods"]])

	def test_unknown_period_is_a_validation_error(self):
		self.two_lists()
		with self.assertRaises(frappe.ValidationError):
			self.call("nope|2020-01-01|2020-12-31")

	def test_today_is_next_holiday(self):
		name = self.holiday_list(
			"Today",
			days(-30),
			days(30),
			[(-5, "Past"), (0, "Today Fest"), (9, "Later")],
		)
		self.assign(name, days(-30))
		out = self.call()
		self.assertEqual(out["next_holiday"]["date"], days(0))
		self.assertEqual(out["next_holiday"]["description"], "Today Fest")
		self.assertEqual(out["next_holiday"]["days_to"], 0)
		today_row = next(h for h in out["holidays"] if h["date"] == days(0))
		self.assertFalse(today_row["is_past"])

	def test_next_holiday_crosses_period(self):
		first = self.holiday_list("CrossA", days(-100), days(100), [(-50, "Past A")])
		second = self.holiday_list("CrossB", days(20), days(200), [(40, "Next B")])
		self.assign(first, days(-100))
		self.assign(second, days(20))
		out = self.call()
		self.assertEqual([h["description"] for h in out["holidays"]], ["Past A"])
		self.assertEqual(out["next_holiday"]["description"], "Next B")
		self.assertEqual(out["next_holiday"]["date"], days(40))
		self.assertEqual(out["next_holiday"]["days_to"], 40)

	def test_description_html_stripped(self):
		name = self.holiday_list(
			"Html",
			days(-30),
			days(30),
			[(4, "<p>Onam &amp; <b>Feast</b></p>\n<div>day</div>")],
		)
		self.assign(name, days(-30))
		out = self.call()
		self.assertEqual(out["holidays"][0]["description"], "Onam & Feast day")
		self.assertEqual(out["next_holiday"]["description"], "Onam & Feast day")

	def test_no_holiday_list_gives_empty(self):
		out = self.call()
		self.assertEqual(out["periods"], [])
		self.assertIsNone(out["period"])
		self.assertEqual(out["holidays"], [])
		self.assertIsNone(out["next_holiday"])
		self.assertIn("server_time", out)

	def test_disabled_returns_not_enabled(self):
		name = self.holiday_list("Off", days(-30), days(30), [(4, "Fest")])
		self.assign(name, days(-30))
		self.set_flag(0)
		with self.assertRaises(frappe.PermissionError) as raised:
			self.call()
		self.assertIn("Not enabled", str(raised.exception))

	def test_services_has_holidays_flag(self):
		self.assertTrue(home.services(self.user)["holidays"])
		frappe.set_user(self.user)
		try:
			self.assertTrue(ess.home()["services"]["holidays"])
		finally:
			frappe.set_user("Administrator")
		self.set_flag(0)
		self.assertFalse(home.services(self.user)["holidays"])
