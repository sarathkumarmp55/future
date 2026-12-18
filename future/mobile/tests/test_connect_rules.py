from datetime import date, timedelta
from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, now_datetime

from future.mobile.connect import leave_days, rules
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

EL, DOT, CL = "Test Rules EL", "Test Rules DOT", "Test Rules CL"


def _leave_type(name, **kw):
	if not frappe.db.exists("Leave Type", name):
		frappe.get_doc(
			{"doctype": "Leave Type", "leave_type_name": name, "include_holiday": 1, **kw}
		).insert(ignore_permissions=True)


def _employee(first, gender):
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"custom_payroll_group": "Staff",
			"first_name": first,
			"last_name": "Rules",
			"gender": gender,
			"date_of_birth": "1990-01-01",
			"date_of_joining": "2020-01-01",
			"company": seed.COMPANY,
			"status": "Active",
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


class TestConnectRules(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()

	def setUp(self):
		for name in (EL, DOT, CL):
			_leave_type(name)
		frappe.db.set_single_value(
			"Future Connect Settings",
			{
				"el_leave_type": EL,
				"dot_leave_type": DOT,
				"cl_leave_type": CL,
				"el_min_days": 3,
				"el_max_days": 7,
				"dot_max_per_month": 1,
				"dot_allowed_gender": "Female",
				"regularisation_max_per_month": 5,
			},
		)
		clear_settings_cache()
		self.female = _employee("Fem", "Female")
		self.male = _employee("Mal", "Male")
		self.monday = _monday()

	def tearDown(self):
		clear_settings_cache()

	def _days(self, n):
		return self.monday - timedelta(days=1), self.monday - timedelta(days=1) + timedelta(days=n - 1)

	def test_el_two_days_rejected(self):
		d1, d2 = self._days(2)
		with self.assertRaisesRegex(frappe.ValidationError, "Earned Leave must be between 3 and 7 days"):
			rules.validate_leave_application(_leave(self.female, EL, d1, d2))

	def test_el_eight_days_rejected(self):
		d1, d2 = self._days(8)
		with self.assertRaisesRegex(frappe.ValidationError, "Earned Leave must be between 3 and 7 days"):
			rules.validate_leave_application(_leave(self.female, EL, d1, d2))

	def test_el_three_days_ok(self):
		d1, d2 = self._days(3)
		rules.validate_leave_application(_leave(self.female, EL, d1, d2))

	def test_dot_male_rejected(self):
		with self.assertRaisesRegex(frappe.ValidationError, "DOT Leave is only available to female"):
			rules.validate_leave_application(_leave(self.male, DOT, self.monday, self.monday))

	def test_dot_second_day_same_month_rejected(self):
		_store_leave(self.female, DOT, self.monday, self.monday, status="Approved")
		later = self.monday + timedelta(days=8)
		with self.assertRaisesRegex(frappe.ValidationError, "Only 1 day\\(s\\) of DOT Leave are allowed per month"):
			rules.validate_leave_application(_leave(self.female, DOT, later, later))

	def test_dot_rejected_and_cancelled_do_not_count(self):
		_store_leave(self.female, DOT, self.monday, self.monday, status="Rejected")
		_store_leave(self.female, DOT, self.monday + timedelta(days=1), self.monday + timedelta(days=1), status="Cancelled")
		later = self.monday + timedelta(days=8)
		rules.validate_leave_application(_leave(self.female, DOT, later, later))

	def test_dot_own_document_not_counted(self):
		name = _store_leave(self.female, DOT, self.monday, self.monday)
		doc = _leave(self.female, DOT, self.monday, self.monday)
		doc.name = name
		rules.validate_leave_application(doc)

	@staticmethod
	def _drop_holiday(holiday_list, day):
		frappe.db.delete("Holiday", {"parent": holiday_list, "holiday_date": day, "description": "Test"})

	def test_dot_before_holiday_rejected(self):
		hl = frappe.get_doc("Holiday List", seed.holiday_list_name(now_datetime().year))
		hl.append("holidays", {"holiday_date": self.monday + timedelta(days=1), "description": "Test"})
		hl.save(ignore_permissions=True)
		self.addCleanup(self._drop_holiday, hl.name, self.monday + timedelta(days=1))
		with self.assertRaisesRegex(frappe.ValidationError, "DOT Leave cannot be next to a holiday or week off"):
			rules.validate_leave_application(_leave(self.female, DOT, self.monday, self.monday))

	def test_dot_after_week_off_rejected(self):
		sunday = self.monday - timedelta(days=1)  # Saturday before is a week off
		with self.assertRaisesRegex(frappe.ValidationError, "DOT Leave cannot be next to a holiday or week off"):
			rules.validate_leave_application(_leave(self.female, DOT, sunday, sunday))

	def test_dot_midweek_ok(self):
		wed = self.monday + timedelta(days=2)
		rules.validate_leave_application(_leave(self.female, DOT, wed, wed))

	def test_other_leave_types_untouched(self):
		d1, d2 = self._days(1)
		rules.validate_leave_application(_leave(self.male, CL, d1, d2))

	def test_regularisation_sixth_in_month_rejected(self):
		for i in range(5):
			day = self.monday + timedelta(days=i)
			doc = frappe.get_doc(
				{"doctype": "Attendance Request", "employee": self.female, "from_date": day, "to_date": day,
				 "reason": "Work From Home", "company": seed.COMPANY}
			)
			doc.name = frappe.generate_hash(length=10)
			doc.db_insert()
		cancelled = frappe.get_doc(
			{"doctype": "Attendance Request", "employee": self.female, "from_date": self.monday,
			 "to_date": self.monday, "reason": "Work From Home", "company": seed.COMPANY, "docstatus": 2}
		)
		cancelled.name = frappe.generate_hash(length=10)
		cancelled.db_insert()
		new = frappe.get_doc(
			{"doctype": "Attendance Request", "employee": self.female, "from_date": self.monday + timedelta(days=9),
			 "to_date": self.monday + timedelta(days=9), "reason": "On Duty",
			 "custom_regularisation_reason": "Biometric Device Malfunction", "company": seed.COMPANY}
		)
		with self.assertRaisesRegex(frappe.ValidationError, "Only 5 regularisation requests are allowed per month"):
			rules.validate_attendance_request(new)
		new.from_date = new.to_date = add_days(self.monday, 40)  # a different month
		rules.validate_attendance_request(new)

	def test_on_duty_does_not_count_toward_cap(self):
		for i in range(5):
			day = self.monday + timedelta(days=i)
			doc = frappe.get_doc(
				{"doctype": "Attendance Request", "employee": self.female, "from_date": day, "to_date": day,
				 "reason": "On Duty", "company": seed.COMPANY}
			)
			doc.name = frappe.generate_hash(length=10)
			doc.db_insert()
		new = frappe.get_doc(
			{"doctype": "Attendance Request", "employee": self.female, "from_date": self.monday + timedelta(days=9),
			 "to_date": self.monday + timedelta(days=9), "reason": "On Duty",
			 "custom_regularisation_reason": "Biometric Device Malfunction", "company": seed.COMPANY}
		)
		rules.validate_attendance_request(new)

	def test_rejected_regularisations_do_not_count(self):
		for i in range(5):
			day = self.monday + timedelta(days=i)
			doc = frappe.get_doc(
				{"doctype": "Attendance Request", "employee": self.female, "from_date": day, "to_date": day,
				 "reason": "Work From Home", "company": seed.COMPANY, "hr_api_rejected": 1}
			)
			doc.name = frappe.generate_hash(length=10)
			doc.db_insert()
		new = frappe.get_doc(
			{"doctype": "Attendance Request", "employee": self.female, "from_date": self.monday + timedelta(days=9),
			 "to_date": self.monday + timedelta(days=9), "reason": "On Duty",
			 "custom_regularisation_reason": "Biometric Device Malfunction", "company": seed.COMPANY}
		)
		rules.validate_attendance_request(new)

	# -- regularisation window (working days) --------------------------------------------------

	def _age_request(self, employee, days_ago, reason="Biometric Device Malfunction"):
		day = add_days(getdate(), -days_ago)
		return frappe.get_doc(
			{"doctype": "Attendance Request", "employee": employee, "from_date": day, "to_date": day,
			 "reason": "Work From Home", "custom_regularisation_reason": reason, "company": seed.COMPANY}
		)

	def _with_holidays(self, days_ago):
		"""Make these days (counted back from today) holidays on every employee's list."""
		name = "Test Regularisation Age " + frappe.generate_hash(length=6)
		start = add_days(getdate(), -30)
		frappe.get_doc(
			{"doctype": "Holiday List", "holiday_list_name": name, "from_date": start,
			 "to_date": add_days(getdate(), 5),
			 "holidays": [{"holiday_date": add_days(getdate(), -d), "description": "Off"} for d in days_ago]}
		).insert(ignore_permissions=True)
		# a settings restore commits: delete it, or every run leaves one behind
		self.addCleanup(frappe.delete_doc, "Holiday List", name, force=True, ignore_permissions=True)
		return mock.patch.object(leave_days, "get_holiday_list_for_employee", return_value=name)

	def _set_age(self, days):
		"""Set the window, and act as a plain employee (Administrator is a System Manager: exempt)."""
		frappe.db.set_single_value("Future Connect Settings", "regularisation_max_age_days", days)
		user = "regage.emp@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{"doctype": "User", "email": user, "first_name": "RegAgeEmp", "roles": [{"role": "Employee"}]}
			).insert(ignore_permissions=True)
		frappe.set_user(user)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.clear_document_cache("Future Connect Settings")
		clear_settings_cache()

	def test_regularisation_three_working_days_across_a_weekend_allowed(self):
		self._set_age(3)
		with self._with_holidays((1, 2)):  # two days off in between: working days are T-4, T-3, T
			rules.validate_attendance_request(self._age_request(self.female, 5))

	def test_regularisation_four_working_days_refused(self):
		self._set_age(3)
		with self._with_holidays((1, 2)), self.assertRaisesRegex(
			frappe.ValidationError, "must be requested within 3 working days"
		):
			rules.validate_attendance_request(self._age_request(self.female, 6))

	def test_regularisation_age_limit_zero_is_no_rule(self):
		self._set_age(0)
		rules.validate_attendance_request(self._age_request(self.female, 200))

	def test_regularisation_age_on_duty_exempt(self):
		self._set_age(3)
		# a request whose reason does not count toward the monthly cap (On Duty) is not limited either
		frappe.set_user("Administrator")
		reason = frappe.get_doc(
			{"doctype": "Regularisation Reason", "reason": "Test Age On Duty " + frappe.generate_hash(length=6),
			 "enabled": 1, "counts_toward_limit": 0}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Regularisation Reason", reason.name, force=True, ignore_permissions=True)
		frappe.set_user("regage.emp@example.com")
		rules.validate_attendance_request(self._age_request(self.female, 30, reason=reason.name))
		with self.assertRaisesRegex(frappe.ValidationError, "within 3 working days"):
			rules.validate_attendance_request(self._age_request(self.female, 30))  # a counting reason is limited

	def test_regularisation_age_hr_for_someone_else_exempt_but_own_is_not(self):
		self._set_age(3)
		hr = "regage.hr@example.com"
		if not frappe.db.exists("User", hr):
			frappe.get_doc(
				{"doctype": "User", "email": hr, "first_name": "RegAge", "roles": [{"role": "HR Manager"}]}
			).insert(ignore_permissions=True)
		frappe.db.set_value("Employee", self.male, "user_id", hr)
		old_user = frappe.session.user
		try:
			frappe.set_user(hr)
			rules.validate_attendance_request(self._age_request(self.female, 40))  # someone else
			with self.assertRaisesRegex(frappe.ValidationError, "within 3 working days"):
				rules.validate_attendance_request(self._age_request(self.male, 40))  # own
		finally:
			frappe.set_user(old_user)

	def test_regularisation_age_not_rechecked_when_date_unchanged(self):
		self._set_age(3)
		doc = self._age_request(self.female, 40)
		doc.name = frappe.generate_hash(length=10)
		doc.db_insert()
		saved = frappe.get_doc("Attendance Request", doc.name)
		saved._doc_before_save = frappe.get_doc("Attendance Request", doc.name)  # what save() sets
		saved.explanation = "edited"
		rules.validate_attendance_request(saved)

	def test_cl_span_across_months_checked_per_month(self):
		year = now_datetime().year + 1
		for m, (a, b) in ((1, (f"{year}-01-01", f"{year}-01-31")), (2, (f"{year}-02-01", f"{year}-02-28"))):
			frappe.get_doc(
				{"doctype": "Leave Allocation", "employee": self.female, "leave_type": CL, "from_date": a,
				 "to_date": b, "new_leaves_allocated": 1}
			).insert(ignore_permissions=True).submit()
		# HRMS itself refuses a normal insert of this (LeaveAcrossAllocationsError, "Application period
		# cannot be across two allocation records"), so call our validator directly on the unsaved doc.
		doc = _leave(self.female, CL, f"{year}-01-31", f"{year}-02-01")
		rules.validate_leave_application(doc)  # the rules add no per-month CL cap


class TestSplitLeave(seed.RestoreConnectSettings, IntegrationTestCase):
	"""CL/SL are allocated per calendar month, so the apply endpoint splits a month-crossing request."""

	DELETE_NEW_EMPLOYEES = True

	CL_TYPE, SL_TYPE, EL_TYPE = "Test Split CL", "Test Split SL", "Test Split EL"
	USER = "fatma@alnoor.test"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()
		cls.employee = frappe.db.get_value("Employee", {"user_id": cls.USER}, "name")

	def setUp(self):
		for name in (self.CL_TYPE, self.SL_TYPE, self.EL_TYPE):
			_leave_type(name)
		year = now_datetime().year + 1
		self.year = year
		for lt in (self.CL_TYPE, self.EL_TYPE):
			for a, b in ((f"{year}-01-01", f"{year}-01-31"), (f"{year}-02-01", f"{year}-02-28")):
				if not frappe.db.exists(
					"Leave Allocation",
					{"employee": self.employee, "leave_type": lt, "from_date": a, "docstatus": 1},
				):
					frappe.get_doc(
						{"doctype": "Leave Allocation", "employee": self.employee, "leave_type": lt,
						 "from_date": a, "to_date": b, "new_leaves_allocated": 5}
					).insert(ignore_permissions=True).submit()
		# February has no SL allocation, so a part in it fails.
		for a, b in ((f"{year}-01-01", f"{year}-01-31"),):
			if not frappe.db.exists(
				"Leave Allocation",
				{"employee": self.employee, "leave_type": self.SL_TYPE, "from_date": a, "docstatus": 1},
			):
				frappe.get_doc(
					{"doctype": "Leave Allocation", "employee": self.employee, "leave_type": self.SL_TYPE,
					 "from_date": a, "to_date": b, "new_leaves_allocated": 5}
				).insert(ignore_permissions=True).submit()
		frappe.db.set_single_value(
			"Future Connect Settings",
			{"cl_leave_type": self.CL_TYPE, "sl_leave_type": self.SL_TYPE, "el_leave_type": self.EL_TYPE,
			 "el_min_days": 1, "el_max_days": 31},
		)
		clear_settings_cache()
		self._clean()
		frappe.set_user(self.USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._clean()
		clear_settings_cache()

	def _clean(self):
		# apply() commits its work (run_locked), so the applications outlive the test's rollback
		frappe.db.delete(
			"Leave Application",
			{"employee": self.employee, "leave_type": ("in", (self.CL_TYPE, self.SL_TYPE, self.EL_TYPE))},
		)
		frappe.db.commit()

	def _apply(self, leave_type, from_date, to_date, **kw):
		from future.mobile.api.v1 import leave

		return leave.apply(leave_type, str(from_date), str(to_date), **kw)

	def test_split_by_month_helper(self):
		self.assertEqual(
			rules.split_by_month(date(2027, 1, 30), date(2027, 3, 2)),
			[
				(date(2027, 1, 30), date(2027, 1, 31), None),
				(date(2027, 2, 1), date(2027, 2, 28), None),
				(date(2027, 3, 1), date(2027, 3, 2), None),
			],
		)

	def test_cl_31jan_1feb_creates_two_applications(self):
		res = self._apply(self.CL_TYPE, f"{self.year}-01-31", f"{self.year}-02-01", reason="trip")
		self.assertTrue(res["split"])
		self.assertEqual(len(res["names"]), 2)
		self.assertEqual(res["name"], res["names"][0])
		docs = [frappe.get_doc("Leave Application", n) for n in res["names"]]
		self.assertEqual(
			[(str(d.from_date), str(d.to_date)) for d in docs],
			[(f"{self.year}-01-31",) * 2, (f"{self.year}-02-01",) * 2],
		)
		self.assertTrue(docs[0].custom_split_group)
		self.assertEqual(docs[0].custom_split_group, docs[1].custom_split_group)
		self.assertEqual({d.description for d in docs}, {"trip"})

	def test_single_month_not_split(self):
		res = self._apply(self.CL_TYPE, f"{self.year}-01-10", f"{self.year}-01-11")
		self.assertFalse(res["split"])
		self.assertEqual(res["names"], [res["name"]])
		self.assertFalse(frappe.db.get_value("Leave Application", res["name"], "custom_split_group"))

	def test_el_never_split(self):
		# EL has allocations per month in this test, so HRMS itself refuses the crossing: not split.
		with self.assertRaises(frappe.ValidationError):
			self._apply(self.EL_TYPE, f"{self.year}-01-31", f"{self.year}-02-01")
		self.assertFalse(
			frappe.db.exists("Leave Application", {"employee": self.employee, "leave_type": self.EL_TYPE})
		)

	def test_part_failure_keeps_none(self):
		# no February SL allocation: the second part fails, the first must not be kept
		with self.assertRaises(frappe.ValidationError):
			self._apply(self.SL_TYPE, f"{self.year}-01-31", f"{self.year}-02-01")
		# the failing part's own error message is still queued for the response
		self.assertTrue(frappe.local.message_log)
		self.assertFalse(
			frappe.db.exists("Leave Application", {"employee": self.employee, "leave_type": self.SL_TYPE})
		)

	def test_half_day_kept_on_its_part(self):
		res = self._apply(
			self.CL_TYPE, f"{self.year}-01-31", f"{self.year}-02-01", half_day=1,
			half_day_date=f"{self.year}-02-01",
		)
		first, second = (frappe.get_doc("Leave Application", n) for n in res["names"])
		self.assertFalse(first.half_day)
		self.assertTrue(second.half_day)
		self.assertEqual(str(second.half_day_date), f"{self.year}-02-01")
		self.assertEqual(second.total_leave_days, 0.5)

	def test_preview_lists_parts(self):
		from future.mobile.api.v1 import leave

		res = leave.preview(self.CL_TYPE, f"{self.year}-01-31", f"{self.year}-02-01")
		self.assertEqual([p["days"] for p in res["parts"]], [1, 1])
		self.assertEqual(res["days"], 2)

	def test_half_day_without_date_totals_unsplit_days(self):
		from future.mobile.api.v1 import leave

		res = self._apply(self.CL_TYPE, f"{self.year}-01-31", f"{self.year}-02-01", half_day=1)
		total = sum(frappe.db.get_value("Leave Application", n, "total_leave_days") for n in res["names"])
		self.assertEqual(total, 2.0)
		pre = leave.preview(self.CL_TYPE, f"{self.year}-01-31", f"{self.year}-02-01", half_day=1)
		self.assertEqual(pre["days"], 2.0)

	def test_deadlock_on_part_two_propagates(self):
		from unittest import mock

		calls = {"n": 0}

		def fake_insert(doc, *a, **k):
			calls["n"] += 1
			if calls["n"] == 2:
				raise frappe.QueryDeadlockError()
			return real_insert(doc, *a, **k)

		from frappe.model.document import Document

		real_insert = Document.insert
		with mock.patch.object(Document, "insert", fake_insert), self.assertRaises(frappe.QueryDeadlockError):
			self._apply(self.CL_TYPE, f"{self.year}-01-31", f"{self.year}-02-01")
