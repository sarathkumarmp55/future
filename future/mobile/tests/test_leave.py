import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, nowdate

from future.mobile.api.v1 import leave
from future.mobile.tests.seed import holiday_list_name, run

EMPLOYEE_USER = "fatma@alnoor.test"


def _holiday_dates(seed):
	hl = frappe.db.get_value("Company", seed["company"], "default_holiday_list")
	return {getdate(d) for d in frappe.get_all("Holiday", {"parent": hl}, pluck="holiday_date")}


# Days from the Monday the tests may use (the longest request spans three weeks); they must all
# fall in one allocation year.
WINDOW_DAYS = 28


def _free_week(seed):
	"""Monday of the first future week with no non-weekend holiday whose next WINDOW_DAYS days lie in
	one year. The seed allocates this year and the next, so late in December this is a January
	week of next year; there is always one, so tests never skip for want of dates."""
	holidays = _holiday_dates(seed)
	today = getdate(nowdate())
	monday = getdate(add_days(today, 7 - today.weekday()))
	for _week in range(60):
		days = [getdate(add_days(monday, i)) for i in range(7)]
		same_year = getdate(add_days(monday, WINDOW_DAYS - 1)).year == monday.year
		if same_year and not any(d in holidays for d in days if d.weekday() not in (4, 5)):
			return monday
		monday = getdate(add_days(monday, 7))
	raise AssertionError("No holiday-free future week: is the seed's holiday list in place?")


class TestLeaveRead(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)
		cls._holiday_list = frappe.db.get_value("Company", cls.seed["company"], "default_holiday_list")

	def setUp(self):
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_balances_show_seeded_allocations(self):
		rows = {r["leave_type"]: r for r in leave.balances()}
		self.assertEqual(list(r["leave_type"] for r in leave.balances()), sorted(rows))
		self.assertEqual(rows["Annual Leave"]["allocated"], 30)
		self.assertEqual(rows["Annual Leave"]["balance"], 30)
		self.assertEqual(rows["Annual Leave"]["taken"], 0)
		self.assertEqual(rows["Annual Leave"]["pending"], 0)
		self.assertEqual(rows["Sick Leave"]["allocated"], 10)
		self.assertEqual(set(rows["Sick Leave"]), {"leave_type", "allocated", "taken", "pending", "balance"})

	def test_types_include_allocated_and_lwp_flag(self):
		types = {t["leave_type"]: t["is_lwp"] for t in leave.types()}
		self.assertIs(types["Annual Leave"], False)
		self.assertIn("Sick Leave", types)
		lwp = frappe.get_all("Leave Type", {"is_lwp": 1}, pluck="name")
		for name in lwp:
			self.assertIs(types[name], True)

	def _add_holiday(self, date, description):
		frappe.set_user("Administrator")
		hl = frappe.get_doc("Holiday List", self._holiday_list)
		hl.append("holidays", {"holiday_date": date, "description": description})
		hl.save(ignore_permissions=True)
		frappe.set_user(EMPLOYEE_USER)

	def _free_date(self, candidates):
		taken = _holiday_dates(self.seed)
		for d in candidates:
			d = getdate(d)
			if d.weekday() not in (4, 5) and d not in taken:
				return d
		self.fail("no free working day for the test holiday")

	def _future_and_past(self):
		"""Free working days within the seeded holiday list (last year to next year), so there is
		always one before today and one after it, whatever the date."""
		today = getdate(nowdate())
		future = self._free_date(add_days(today, i) for i in range(1, 60))
		past = self._free_date(add_days(today, -i) for i in range(1, 60))
		return future, past

	def test_holidays_upcoming_only_by_default(self):
		future, past = self._future_and_past()
		self._add_holiday(future, "Test Future Day")
		self._add_holiday(past, "Test Past Day")
		today = getdate(nowdate())
		rows = leave.holidays()
		descriptions = [r["description"] for r in rows]
		self.assertIn("Test Future Day", descriptions)
		self.assertNotIn("Test Past Day", descriptions)
		self.assertTrue(all(getdate(r["date"]) >= today for r in rows))
		self.assertIn({"date": str(future), "description": "Test Future Day"}, rows)
		self.assertEqual(rows, sorted(rows, key=lambda r: r["date"]))

	def test_holidays_all_includes_past(self):
		_future, past = self._future_and_past()
		self._add_holiday(past, "Test Past Day")
		self.assertIn("Test Past Day", [r["description"] for r in leave.holidays(upcoming_only=0)])
		self.assertNotIn("Test Past Day", [r["description"] for r in leave.holidays(upcoming_only=1)])

	def test_seed_holidays_stay_upcoming_on_rerun(self):
		"""The seed re-places its holidays relative to each run's today."""
		from future.mobile.tests import seed as seed_mod

		frappe.set_user("Administrator")
		year = getdate(nowdate()).year
		self.assertEqual(self._holiday_list, holiday_list_name(year))
		january = [add_days(getdate(f"{year}-01-01"), i) for i in range(31)]
		national = self._free_date(january)
		company = self._free_date(d for d in january if getdate(d) > national)
		hl = frappe.get_doc("Holiday List", self._holiday_list)
		for h in hl.holidays:  # simulate a first run months ago
			if h.description in ("National Day", "Company Day"):
				h.holiday_date = national if h.description == "National Day" else company
		hl.save(ignore_permissions=True)
		seeded = ("National Day", "Company Day")
		placed = {getdate(h.holiday_date) for h in hl.holidays if h.description in seeded}
		self.assertEqual(placed, {national, company})
		seed_mod.run()
		frappe.set_user(EMPLOYEE_USER)
		descriptions = [r["description"] for r in leave.holidays()]
		self.assertIn("National Day", descriptions)
		self.assertIn("Company Day", descriptions)
		self.assertEqual(descriptions.count("National Day"), 1)

	def test_preview_two_weekdays(self):
		r = leave.preview("Annual Leave", str(self.monday), str(add_days(self.monday, 1)))
		self.assertEqual(r["days"], 2)
		self.assertEqual(r["balance"], 30)
		self.assertEqual(r["balance_after"], 28)
		self.assertEqual(r["approver"], {"user": "salim@alnoor.test", "full_name": "Salim Al-Harthy"})

	def test_preview_excludes_weekend(self):
		thursday = add_days(self.monday, 3)
		sunday = add_days(self.monday, 6)
		r = leave.preview("Annual Leave", str(thursday), str(sunday))
		self.assertEqual(r["days"], 2)

	def test_preview_half_day_single_date(self):
		r = leave.preview(
			"Annual Leave", str(self.monday), str(self.monday), half_day=1, half_day_date=str(self.monday)
		)
		self.assertEqual(r["days"], 0.5)
		self.assertEqual(r["balance_after"], 29.5)

	def test_preview_to_before_from_rejected(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			leave.preview("Annual Leave", str(add_days(self.monday, 1)), str(self.monday))
		self.assertIn("To date cannot be before from date", str(ctx.exception))

	def test_preview_half_day_date_outside_range_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			leave.preview(
				"Annual Leave",
				str(self.monday),
				str(add_days(self.monday, 1)),
				half_day=1,
				half_day_date=str(add_days(self.monday, 5)),
			)

	def test_preview_lwp_has_no_balance(self):
		if not frappe.db.exists("Leave Type", "Unpaid Test Leave"):
			frappe.get_doc(
				{"doctype": "Leave Type", "leave_type_name": "Unpaid Test Leave", "is_lwp": 1}
			).insert(ignore_permissions=True)
		r = leave.preview("Unpaid Test Leave", str(self.monday), str(self.monday))
		self.assertIsNone(r["balance"])
		self.assertIsNone(r["balance_after"])
		self.assertEqual(r["days"], 1)

	def test_preview_unknown_leave_type(self):
		with self.assertRaises(frappe.ValidationError):
			leave.preview("Nope Leave", str(self.monday), str(self.monday))

	def test_preview_arabic_validation_messages(self):
		frappe.local.lang = "ar"
		try:
			with self.assertRaises(frappe.ValidationError) as ctx:
				leave.preview("Annual Leave", str(add_days(self.monday, 1)), str(self.monday))
			self.assertIn("تاريخ النهاية لا يمكن أن يسبق تاريخ البداية", str(ctx.exception))
			with self.assertRaises(frappe.ValidationError) as ctx:
				leave.preview(
					"Annual Leave",
					str(self.monday),
					str(add_days(self.monday, 1)),
					half_day=1,
					half_day_date=str(add_days(self.monday, 5)),
				)
			self.assertIn("يجب أن يكون تاريخ نصف اليوم بين تاريخ البداية وتاريخ النهاية", str(ctx.exception))
			self.assertNotIn("<br>", str(ctx.exception))
			with self.assertRaises(frappe.ValidationError) as ctx:
				leave.preview("Annual Leave", "", "")
			self.assertIn("مطلوبان", str(ctx.exception))
		finally:
			frappe.local.lang = "en"

	def test_preview_empty_dates_rejected(self):
		for args in (("", ""), (str(self.monday), ""), ("", str(self.monday))):
			with self.assertRaises(frappe.ValidationError):
				leave.preview("Annual Leave", *args)

	def test_unreadable_dates_are_invalid_not_500(self):
		"""getdate reads "0000-00-00" and "0001-01-01" as no date (a TypeError, so a 500, at the
		comparison); preview and apply share the parsing."""
		day = str(self.monday)
		for bad in ("0000-00-00", "0001-01-01", "not a date"):
			for args, kwargs in (
				((bad, day), {}),
				((day, bad), {}),
				((day, day), {"half_day": 1, "half_day_date": bad}),
			):
				for call in (leave.preview, leave.apply):
					with self.subTest(bad=bad, args=args, kwargs=kwargs, call=call.__name__):
						with self.assertRaises(frappe.ValidationError) as ctx:
							call("Annual Leave", *args, **kwargs)
						self.assertIn("Invalid date.", str(ctx.exception))
		frappe.set_user("Administrator")
		self.assertFalse(
			frappe.db.exists("Leave Application", {"employee": self.seed["employee"], "from_date": day})
		)

	def test_preview_multi_day_half_day_without_date_counts_full_days(self):
		# Same as the Leave Application doctype: no half_day_date, no half day, and no error
		r = leave.preview("Annual Leave", str(self.monday), str(add_days(self.monday, 1)), half_day=1)
		self.assertEqual(r["days"], 2)
