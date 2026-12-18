"""Per Leave Type policy rules (connect.leave_rules), through rules.validate_leave_application as the
Leave Application validate hook runs them."""

from datetime import date, timedelta

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_months, getdate, now_datetime, nowdate

from future.mobile.connect import leave_rules, rules
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

LT_A, LT_B, EL, DOT = "Test LP Alpha", "Test LP Beta", "Test LP EL", "Test LP DOT"
TYPES = (LT_A, LT_B, EL, DOT)


def _leave_type(name):
	if not frappe.db.exists("Leave Type", name):
		frappe.get_doc({"doctype": "Leave Type", "leave_type_name": name, "include_holiday": 1}).insert(
			ignore_permissions=True
		)


def _clear_rules(name):
	values = {}
	for df in frappe.get_meta("Leave Type").fields:
		if df.fieldname in leave_rules.RULE_FIELDS:
			values[df.fieldname] = None if df.fieldtype in ("Link", "Small Text", "Data") else 0
	frappe.db.set_value("Leave Type", name, values)


def _set_rules(name, **values):
	frappe.db.set_value("Leave Type", name, {f"custom_{k}": v for k, v in values.items()})


def _employee(first, gender="Female", **kw):
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"custom_payroll_group": "Staff",
			"first_name": first,
			"last_name": "Policy",
			"gender": gender,
			"date_of_birth": "1990-01-01",
			"date_of_joining": "2020-01-01",
			"company": seed.COMPANY,
			"status": "Active",
			**kw,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _monday():
	"""A Monday in March of next year, inside the seeded holiday list (Friday and Saturday off)."""
	d = date(now_datetime().year + 1, 3, 1)
	while d.weekday() != 0:
		d += timedelta(days=1)
	return d


def _leave(employee, leave_type, from_date, to_date, **kw):
	return frappe.get_doc(
		{
			"doctype": "Leave Application",
			"employee": employee,
			"leave_type": leave_type,
			"from_date": from_date,
			"to_date": to_date,
			"company": seed.COMPANY,
			"status": "Open",
			**kw,
		}
	)


def _store_leave(employee, leave_type, from_date, to_date, **kw):
	"""Insert straight into the table: a prior application the rules must see, without validators."""
	doc = _leave(employee, leave_type, from_date, to_date, **kw)
	doc.name = frappe.generate_hash(length=10)
	doc.set_new_name = lambda *a, **k: None
	doc.db_insert()
	return doc.name


def _check(doc):
	rules.validate_leave_application(doc)


EMPLOYEE_ONLY_USER = "lp.employee@alnoor.test"
HR_MANAGER_USER = "lp.hrmanager@alnoor.test"


def _act_as_employee(employee):
	"""Sign in as the employee themselves: a user holding only the Employee role, linked to them."""
	if not frappe.db.exists("User", EMPLOYEE_ONLY_USER):
		user = frappe.get_doc(
			{"doctype": "User", "email": EMPLOYEE_ONLY_USER, "first_name": "LP", "send_welcome_email": 0}
		)
		user.insert(ignore_permissions=True)
		user.add_roles("Employee")
	frappe.db.set_value("Employee", {"user_id": EMPLOYEE_ONLY_USER}, "user_id", None)
	frappe.db.set_value("Employee", employee, "user_id", EMPLOYEE_ONLY_USER)
	frappe.set_user(EMPLOYEE_ONLY_USER)


class TestLeaveRules(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", {"user_id": EMPLOYEE_ONLY_USER}, "user_id", None)
		for user in (EMPLOYEE_ONLY_USER, HR_MANAGER_USER):
			if frappe.db.exists("User", user):
				frappe.delete_doc("User", user, force=True, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		for name in TYPES:
			_leave_type(name)
			_clear_rules(name)
		# the notice-period rule is on once any leave type allows notice: start with none that does
		self._notice_before = frappe.get_all("Leave Type", {"custom_allowed_in_notice": 1}, pluck="name")
		for name in self._notice_before:
			frappe.db.set_value("Leave Type", name, "custom_allowed_in_notice", 0)
		frappe.db.set_single_value(
			"Future Connect Settings",
			{
				"el_leave_type": EL,
				"dot_leave_type": DOT,
				"el_min_days": 3,
				"el_max_days": 7,
				"dot_max_per_month": 1,
				"dot_allowed_gender": "Female",
				"permanent_rule": "Confirmation Date",
				"permanent_employment_types": "Permanent",
			},
		)
		clear_settings_cache()
		self.emp = _employee("Fem", "Female")
		self.male = _employee("Mal", "Male")
		# an employee ID can come back after a test deleted its employee: no resignation of the old one
		frappe.db.delete("Resignation", {"employee": ("in", (self.emp, self.male))})
		self.monday = _monday()
		self.today = getdate(nowdate())

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in TYPES:
			_clear_rules(name)
		for name in self._notice_before:
			frappe.db.set_value("Leave Type", name, "custom_allowed_in_notice", 1)
		clear_settings_cache()

	def _days(self, start, n):
		return start, start + timedelta(days=n - 1)

	# -- no rules ------------------------------------------------------------------------------------

	def test_no_rules_identical_to_today(self):
		# a leave type with no rule: anything goes, as before
		_check(_leave(self.male, LT_A, *self._days(self.monday, 20)))
		_check(_leave(self.male, LT_A, self.today - timedelta(days=60), self.today - timedelta(days=60)))
		# EL and DOT keep their settings rules and their messages
		with self.assertRaisesRegex(frappe.ValidationError, "Earned Leave must be between 3 and 7 days"):
			_check(_leave(self.emp, EL, *self._days(self.monday, 2)))
		_check(_leave(self.emp, EL, *self._days(self.monday, 3)))
		with self.assertRaisesRegex(frappe.ValidationError, "DOT Leave is only available to female"):
			_check(_leave(self.male, DOT, self.monday, self.monday))
		with self.assertRaisesRegex(
			frappe.ValidationError, "DOT Leave cannot be next to a holiday or week off"
		):
			_check(_leave(self.emp, DOT, self.monday - timedelta(days=1), self.monday - timedelta(days=1)))
		wed = self.monday + timedelta(days=2)
		_store_leave(self.emp, DOT, self.monday, self.monday, status="Approved")
		with self.assertRaisesRegex(
			frappe.ValidationError, "Only 1 day\\(s\\) of DOT Leave are allowed per month"
		):
			_check(_leave(self.emp, DOT, wed + timedelta(days=7), wed + timedelta(days=7)))

	def test_leave_type_value_wins_over_settings(self):
		_set_rules(EL, max_days_per_application=10)
		_check(_leave(self.emp, EL, *self._days(self.monday, 9)))
		with self.assertRaisesRegex(frappe.ValidationError, "Earned Leave must be between 3 and 10 days"):
			_check(_leave(self.emp, EL, *self._days(self.monday, 11)))
		_set_rules(DOT, allowed_gender="Male")
		_check(_leave(self.male, DOT, self.monday + timedelta(days=2), self.monday + timedelta(days=2)))

	# -- one test per rule ---------------------------------------------------------------------------

	def test_allowed_gender(self):
		_set_rules(LT_A, allowed_gender="Female")
		_check(_leave(self.emp, LT_A, self.monday, self.monday))
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} is only available to female employees"):
			_check(_leave(self.male, LT_A, self.monday, self.monday))

	def test_permanent_only(self):
		_set_rules(LT_A, permanent_only=1)
		frappe.db.set_value("Employee", self.emp, "final_confirmation_date", self.monday - timedelta(days=1))
		_check(_leave(self.emp, LT_A, self.monday, self.monday))
		frappe.db.set_value("Employee", self.emp, "final_confirmation_date", self.monday + timedelta(days=5))
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} is only for permanent employees"):
			_check(_leave(self.emp, LT_A, self.monday, self.monday))
		self.assertFalse(leave_rules.is_permanent(self.emp, self.monday))
		self.assertTrue(leave_rules.is_permanent(self.emp, self.monday + timedelta(days=5)))

		# the Employment Type rule
		frappe.db.set_single_value(
			"Future Connect Settings",
			{"permanent_rule": "Employment Type", "permanent_employment_types": "Permanent\nFull-time"},
		)
		clear_settings_cache()
		frappe.db.set_value("Employee", self.emp, "employment_type", "Probation")
		self.assertFalse(leave_rules.is_permanent(self.emp, self.monday))
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} is only for permanent employees"):
			_check(_leave(self.emp, LT_A, self.monday, self.monday))
		frappe.db.set_value("Employee", self.emp, "employment_type", "Full-time")
		self.assertTrue(leave_rules.is_permanent(self.emp, self.monday))
		_check(_leave(self.emp, LT_A, self.monday, self.monday))

	def test_min_service_months(self):
		_set_rules(LT_A, min_service_months=12)
		_check(_leave(self.emp, LT_A, self.monday, self.monday))
		frappe.db.set_value("Employee", self.emp, "date_of_joining", add_months(self.monday, -6))
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} needs 12 months of service"):
			_check(_leave(self.emp, LT_A, self.monday, self.monday))
		eligible = getdate(add_months(self.monday, 6))
		_check(_leave(self.emp, LT_A, eligible, eligible))

	def test_min_max_days_per_application(self):
		_set_rules(LT_A, min_days_per_application=2)
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} needs at least 2 days per application"):
			_check(_leave(self.emp, LT_A, self.monday, self.monday, half_day=1, half_day_date=self.monday))
		_check(_leave(self.emp, LT_A, *self._days(self.monday, 2)))
		_set_rules(LT_A, min_days_per_application=0, max_days_per_application=5)
		_check(_leave(self.emp, LT_A, *self._days(self.monday, 5)))
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} allows at most 5 days per application"):
			_check(_leave(self.emp, LT_A, *self._days(self.monday, 6)))
		_set_rules(LT_A, min_days_per_application=2, max_days_per_application=5)
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} must be between 2 and 5 days"):
			_check(_leave(self.emp, LT_A, *self._days(self.monday, 6)))

	def test_max_days_per_month(self):
		_set_rules(LT_A, max_days_per_month=2)
		_store_leave(self.emp, LT_A, self.monday, self.monday, status="Approved", docstatus=1)
		_store_leave(self.emp, LT_A, self.monday, self.monday, status="Rejected")  # does not count
		_check(_leave(self.emp, LT_A, self.monday + timedelta(days=2), self.monday + timedelta(days=2)))
		with self.assertRaisesRegex(
			frappe.ValidationError, f"Only 2 day\\(s\\) of {LT_A} are allowed per month"
		):
			_check(_leave(self.emp, LT_A, *self._days(self.monday + timedelta(days=2), 2)))

	def test_month_cap_splits_across_months_and_half_days(self):
		y = self.monday.year
		_set_rules(LT_A, max_days_per_month=2)
		_store_leave(self.emp, LT_A, date(y, 1, 29), date(y, 1, 29), status="Approved")
		_store_leave(
			self.emp,
			LT_A,
			date(y, 1, 30),
			date(y, 1, 30),
			status="Open",
			half_day=1,
			half_day_date=date(y, 1, 30),
		)
		# January: 1.5 taken + 0.5 (the half day on the 31st) = 2; February: 2
		crossing = {"half_day": 1, "half_day_date": date(y, 1, 31)}
		_check(_leave(self.emp, LT_A, date(y, 1, 31), date(y, 2, 2), **crossing))
		# without the half day January would be 2.5
		with self.assertRaisesRegex(
			frappe.ValidationError, f"Only 2 day\\(s\\) of {LT_A} are allowed per month"
		):
			_check(_leave(self.emp, LT_A, date(y, 1, 31), date(y, 2, 2)))
		# a half day already in February makes February 2.5
		_store_leave(
			self.emp,
			LT_A,
			date(y, 2, 10),
			date(y, 2, 10),
			status="Open",
			half_day=1,
			half_day_date=date(y, 2, 10),
		)
		with self.assertRaisesRegex(frappe.ValidationError, "allowed per month \\(February"):
			_check(_leave(self.emp, LT_A, date(y, 1, 31), date(y, 2, 2), **crossing))

	def test_max_days_per_year(self):
		y = self.monday.year
		_set_rules(LT_A, max_days_per_year=20)
		_store_leave(self.emp, LT_A, date(y, 1, 5), date(y, 1, 22), status="Approved")  # 18 days
		_check(_leave(self.emp, LT_A, *self._days(self.monday, 2)))
		with self.assertRaisesRegex(
			frappe.ValidationError, f"Only 20 day\\(s\\) of {LT_A} are allowed per year"
		):
			_check(_leave(self.emp, LT_A, *self._days(self.monday, 3)))
		# across the new year: only the December days count toward this year
		_check(_leave(self.emp, LT_A, date(y, 12, 30), date(y + 1, 1, 5)))

	def test_max_applications_per_service(self):
		_set_rules(LT_A, max_applications_per_service=1)
		_store_leave(self.emp, LT_A, date(2021, 5, 3), date(2021, 5, 4), status="Rejected")
		_check(_leave(self.emp, LT_A, *self._days(self.monday, 3)))
		_store_leave(self.emp, LT_A, date(2022, 5, 3), date(2022, 5, 4), status="Approved", docstatus=1)
		with self.assertRaisesRegex(
			frappe.ValidationError, f"{LT_A} can be taken only 1 time\\(s\\) in your service"
		):
			_check(_leave(self.emp, LT_A, *self._days(self.monday, 3)))

	def test_max_days_per_event_window(self):
		_set_rules(LT_A, max_days_per_event=7, event_window_days=120)
		_store_leave(self.emp, LT_A, *self._days(self.monday, 4), status="Approved")
		later = self.monday + timedelta(days=30)
		_check(_leave(self.emp, LT_A, *self._days(later, 3)))
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} allows at most 7 days per event"):
			_check(_leave(self.emp, LT_A, *self._days(later, 4)))
		# outside the window: a new event
		_check(_leave(self.emp, LT_A, *self._days(self.monday + timedelta(days=200), 7)))

	def test_min_notice_days(self):
		_set_rules(LT_A, min_notice_days=3)
		soon = self.today + timedelta(days=1)
		_act_as_employee(self.emp)  # HR is exempt (test_hr_exempt_from_backdate_and_min_notice)
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} must be applied at least 3 days before"):
			_check(_leave(self.emp, LT_A, soon, soon))
		ok = self.today + timedelta(days=3)
		_check(_leave(self.emp, LT_A, ok, ok))

	def test_backdate_limit_and_exempt_type(self):
		_set_rules(LT_A, backdate_limit_days=5)
		late = self.today - timedelta(days=6)
		_act_as_employee(self.emp)  # HR is exempt (test_hr_exempt_from_backdate_and_min_notice)
		with self.assertRaisesRegex(
			frappe.ValidationError, f"{LT_A} must be applied within 5 days of the leave"
		):
			_check(_leave(self.emp, LT_A, late, late))
		edge = self.today - timedelta(days=5)
		_check(_leave(self.emp, LT_A, edge, edge))
		# the exempt type (0 = no limit), e.g. Sick Leave
		old = self.today - timedelta(days=30)
		_check(_leave(self.emp, LT_B, old, old))

	def test_allowed_in_notice(self):
		resignation = frappe.get_doc(
			{
				"doctype": "Resignation",
				"employee": self.emp,
				"status": "Notice Period",
				"resignation_date": self.monday - timedelta(days=10),
				"lwd": self.monday + timedelta(days=20),
			}
		)
		resignation.name = frappe.generate_hash(length=10)
		resignation.db_insert()
		# the class's clean-up commits and deletes the employee, not its resignations
		self.addCleanup(frappe.db.delete, "Resignation", {"name": resignation.name})
		self.assertTrue(leave_rules.in_notice(self.emp, self.monday, self.monday))
		self.assertFalse(
			leave_rules.in_notice(
				self.emp, self.monday + timedelta(days=21), self.monday + timedelta(days=22)
			)
		)
		# no leave type allows notice yet: no rule
		_check(_leave(self.emp, LT_A, self.monday, self.monday))
		_set_rules(LT_B, allowed_in_notice=1)
		_check(_leave(self.emp, LT_B, self.monday, self.monday))
		with self.assertRaisesRegex(
			frappe.ValidationError, f"Only {LT_B} can be taken while you are serving"
		):
			_check(_leave(self.emp, LT_A, self.monday, self.monday))
		# after the last working day, or for someone not resigning: fine
		_check(_leave(self.emp, LT_A, self.monday + timedelta(days=21), self.monday + timedelta(days=21)))
		_check(_leave(self.male, LT_A, self.monday, self.monday))
		# a resignation still under review is not notice
		frappe.db.set_value("Resignation", resignation.name, "status", "Under Review")
		_check(_leave(self.emp, LT_A, self.monday, self.monday))

	def test_attachment_over_days(self):
		_set_rules(LT_A, attachment_over_days=2)
		_check(_leave(self.emp, LT_A, *self._days(self.monday, 2)))
		with self.assertRaisesRegex(
			frappe.ValidationError, f"{LT_A} of more than 2 days needs a supporting document"
		):
			_check(_leave(self.emp, LT_A, *self._days(self.monday, 3)))
		_check(_leave(self.emp, LT_A, *self._days(self.monday, 3), custom_supporting_document="/files/x.pdf"))

	def test_no_club_except(self):
		tue, wed = self.monday + timedelta(days=1), self.monday + timedelta(days=2)
		_set_rules(LT_A, no_club_except=LT_B)
		other = _store_leave(self.emp, EL, self.monday, self.monday, status="Approved")
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} cannot be taken next to {EL} on"):
			_check(_leave(self.emp, LT_A, tue, tue))
		# the other way round: EL next to an existing Alpha
		frappe.db.delete("Leave Application", {"name": other})
		_store_leave(self.emp, LT_A, wed, wed, status="Open")
		with self.assertRaisesRegex(frappe.ValidationError, f"Earned Leave cannot be taken next to {LT_A}"):
			_check(_leave(self.emp, EL, *self._days(self.monday - timedelta(days=1), 3)))
		# the excepted type may be next to it
		_check(_leave(self.emp, LT_B, tue, tue))
		# the working day before a Sunday is Thursday (Friday and Saturday are off)
		thursday = self.monday + timedelta(days=3)
		_store_leave(self.emp, EL, *self._days(thursday - timedelta(days=2), 3), status="Approved")
		sunday = thursday + timedelta(days=3)
		with self.assertRaisesRegex(frappe.ValidationError, f"{LT_A} cannot be taken next to {EL} on"):
			_check(_leave(self.emp, LT_A, sunday, sunday))

	# -- edges ---------------------------------------------------------------------------------------

	def test_missing_joining_or_confirmation_refuses_clearly(self):
		_set_rules(LT_A, min_service_months=12)
		frappe.db.set_value("Employee", self.emp, "date_of_joining", None)
		with self.assertRaisesRegex(frappe.ValidationError, "date of joining is not set"):
			_check(_leave(self.emp, LT_A, self.monday, self.monday))
		_set_rules(LT_A, min_service_months=0, permanent_only=1)
		frappe.db.set_value("Employee", self.emp, "final_confirmation_date", None)
		with self.assertRaisesRegex(frappe.ValidationError, "confirmation date is not set"):
			_check(_leave(self.emp, LT_A, self.monday, self.monday))
		self.assertFalse(leave_rules.is_permanent(self.emp, self.monday))

	def test_approved_leave_not_revalidated(self):
		name = _store_leave(self.male, LT_A, self.monday, self.monday, status="Approved", docstatus=1)
		_set_rules(LT_A, allowed_gender="Female")
		doc = frappe.get_doc("Leave Application", name)
		doc.description = "edited after approval"
		_check(doc)  # the rule set after approval is not applied to it
		# an open draft is checked again only when its dates or type change
		draft = _store_leave(self.male, LT_A, self.monday, self.monday, status="Open")
		doc = frappe.get_doc("Leave Application", draft)
		doc.description = "note"
		_check(doc)
		doc.to_date = self.monday + timedelta(days=1)
		with self.assertRaisesRegex(frappe.ValidationError, "only available to female"):
			_check(doc)

	# -- Task 2 rulings --------------------------------------------------------------------------------

	def test_hr_exempt_from_backdate_and_min_notice(self):
		"""Ruling LP-6: HR Manager, HR User and System Manager record retroactive or same-day leave in
		Desk; employees are held to the limits."""
		_set_rules(LT_A, backdate_limit_days=5)
		_set_rules(LT_B, min_notice_days=3)
		late = self.today - timedelta(days=30)
		soon = self.today + timedelta(days=1)
		_act_as_employee(self.emp)
		with self.assertRaisesRegex(frappe.ValidationError, "must be applied within 5 days"):
			_check(_leave(self.emp, LT_A, late, late))
		with self.assertRaisesRegex(frappe.ValidationError, "must be applied at least 3 days before"):
			_check(_leave(self.emp, LT_B, soon, soon))
		for user in (seed.HR_USER, "Administrator"):  # HR User; System Manager
			frappe.set_user(user)
			_check(_leave(self.emp, LT_A, late, late))
			_check(_leave(self.emp, LT_B, soon, soon))
		# the exemption covers only those two rules
		_set_rules(LT_A, allowed_gender="Male")
		frappe.set_user(seed.HR_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "only available to male"):
			_check(_leave(self.emp, LT_A, late, late))

	def test_hr_own_leave_not_exempt(self):
		"""Ruling LP-11: the exemption is for recording someone else's leave, not HR's own."""
		_set_rules(LT_A, backdate_limit_days=5)
		late = self.today - timedelta(days=30)
		own = frappe.db.get_value("Employee", {"user_id": seed.HR_USER})
		frappe.set_user(seed.HR_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "must be applied within 5 days"):
			_check(_leave(own, LT_A, late, late))
		_check(_leave(self.emp, LT_A, late, late))  # someone else's: exempt

	def test_hr_manager_exempt_from_backdate(self):
		_set_rules(LT_A, backdate_limit_days=5)
		late = self.today - timedelta(days=30)
		if not frappe.db.exists("User", HR_MANAGER_USER):
			user = frappe.get_doc(
				{"doctype": "User", "email": HR_MANAGER_USER, "first_name": "LP", "send_welcome_email": 0}
			)
			user.insert(ignore_permissions=True)
			user.add_roles("HR Manager")
		frappe.set_user(HR_MANAGER_USER)
		_check(_leave(self.emp, LT_A, late, late))

	def test_no_club_none_means_no_other_leave(self):
		"""Ruling LP-7: "None" (any case) = the leave may not touch any other leave."""
		tue, wed = self.monday + timedelta(days=1), self.monday + timedelta(days=2)
		_set_rules(LT_A, no_club_except="none")
		_store_leave(self.emp, LT_B, self.monday, self.monday, status="Approved")
		with self.assertRaisesRegex(
			frappe.ValidationError, f"{LT_A} cannot be taken next to {LT_B} on .*no other leave"
		):
			_check(_leave(self.emp, LT_A, tue, tue))
		# the other way round: Beta next to an existing Alpha
		_store_leave(self.emp, LT_A, wed, wed, status="Open")
		thu = wed + timedelta(days=1)
		with self.assertRaisesRegex(
			frappe.ValidationError, f"{LT_B} cannot be taken next to {LT_A} on .*no other leave"
		):
			_check(_leave(self.emp, LT_B, thu, thu))
		# not touching: fine
		_check(_leave(self.emp, LT_B, wed + timedelta(days=7), wed + timedelta(days=7)))

	def test_cancelled_leave_does_not_count_per_service(self):
		_set_rules(LT_A, max_applications_per_service=1)
		# approved, then cancelled (docstatus 2): it no longer counts
		_store_leave(self.emp, LT_A, date(2022, 5, 3), date(2022, 5, 4), status="Approved", docstatus=2)
		_check(_leave(self.emp, LT_A, *self._days(self.monday, 3)))
		_store_leave(self.emp, LT_A, date(2023, 5, 3), date(2023, 5, 4), status="Approved", docstatus=1)
		with self.assertRaisesRegex(frappe.ValidationError, "can be taken only 1 time"):
			_check(_leave(self.emp, LT_A, *self._days(self.monday, 3)))

	def test_desk_save_and_submit_of_approved_draft_not_revalidated(self):
		"""A real Desk save and submit (the whole validate chain) of a draft HR set to Approved: a rule
		set after the leave was applied for is not applied to it."""
		employee = frappe.db.get_value("Employee", {"user_id": seed.EMPLOYEE_USER})
		leave_type = "Annual Leave"
		before = frappe.db.get_value("Leave Type", leave_type, list(leave_rules.RULE_FIELDS), as_dict=True)
		self.addCleanup(frappe.db.set_value, "Leave Type", leave_type, before)
		day = self.monday + timedelta(days=21)  # a Monday, a working day
		doc = _leave(employee, leave_type, day, day)
		doc.insert(ignore_permissions=True)
		self.addCleanup(frappe.db.delete, "Leave Ledger Entry", {"transaction_name": doc.name})
		self.addCleanup(frappe.db.delete, "Leave Application", {"name": doc.name})
		_set_rules(leave_type, allowed_gender="Male")  # the seeded employee is female
		doc.reload()
		doc.status = "Approved"
		doc.description = "approved in Desk"
		doc.save(ignore_permissions=True)
		doc.submit()
		self.assertEqual(frappe.db.get_value("Leave Application", doc.name, "docstatus"), 1)
		# a new application of the type is refused by the rule
		with self.assertRaisesRegex(frappe.ValidationError, "only available to male"):
			_leave(employee, leave_type, day + timedelta(days=1), day + timedelta(days=1)).insert(
				ignore_permissions=True
			)
