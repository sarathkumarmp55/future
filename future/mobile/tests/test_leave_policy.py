"""The "Apply policy defaults" HR action and Earned Leave crediting (connect.leave_policy)."""

from datetime import date
from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import cint, flt

from future.hr.consultant.policy import consultant_group
from future.mobile.connect import leave_policy, leave_rules
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

CL, SL, EL, DOT, COMP, LWP = (
	"Test LPD CL",
	"Test LPD SL",
	"Test LPD EL",
	"Test LPD DOT",
	"Test LPD Comp",
	"Test LPD LWP",
)
MARRIAGE, BEREAVEMENT, PATERNITY, MATERNITY = (
	"Test LPD Marriage",
	"Test LPD Bereavement",
	"Test LPD Paternity",
	"Test LPD Maternity",
)
EXISTING = (CL, SL, EL, DOT, COMP, LWP)
NEW = (MARRIAGE, BEREAVEMENT, PATERNITY, MATERNITY)
ALL = EXISTING + NEW
SNAPSHOT_FIELDS = [*leave_rules.RULE_FIELDS, "is_carry_forward", "maximum_carry_forwarded_leaves", "is_lwp"]
SETTINGS_FIELDS = ("el_max_days", "comp_off_valid_days", "regularisation_max_age_days")


def _leave_type(name, **kw):
	if not frappe.db.exists("Leave Type", name):
		frappe.get_doc({"doctype": "Leave Type", "leave_type_name": name, **kw}).insert(
			ignore_permissions=True
		)


def _reset(name):
	values = {"is_carry_forward": 0, "maximum_carry_forwarded_leaves": 0}
	for df in frappe.get_meta("Leave Type").fields:
		if df.fieldname in leave_rules.RULE_FIELDS:
			values[df.fieldname] = None if df.fieldtype in ("Link", "Small Text", "Data") else 0
	frappe.db.set_value("Leave Type", name, values)


def _drop_test_types():
	"""The test leave types, and everything of theirs (seeded employees get EL credited too)."""
	for doctype in ("Leave Ledger Entry", "Leave Allocation", "Leave Application"):
		frappe.db.delete(doctype, {"leave_type": ("in", ALL)})
	frappe.db.delete("Leave Type", {"name": ("in", ALL)})


def _snapshot():
	return {
		"types": {
			name: frappe.db.get_value("Leave Type", name, SNAPSHOT_FIELDS, as_dict=True) for name in ALL
		},
		"settings": {
			f: frappe.db.get_single_value("Future Connect Settings", f)
			for f in SETTINGS_FIELDS
			if frappe.get_meta("Future Connect Settings").has_field(f)
		},
	}


def _employee(first, joining, **kw):
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"custom_payroll_group": "Staff",
			"first_name": first,
			"last_name": "Earned",
			"gender": "Female",
			"date_of_birth": "1990-01-01",
			"date_of_joining": joining,
			"company": seed.COMPANY,
			"status": "Active",
			**kw,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


class _Base(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		_drop_test_types()  # committed by the settings restore that follows
		# the restore puts back the values there were; it does not remove the ones there were not
		added = ("el_auto_credit", leave_policy.APPLIED_FIELD)
		for field in (*added, *(field for field, _default, _new in leave_policy.ROLES.values())):
			if field not in cls._settings_before:
				frappe.db.delete("Singles", {"doctype": "Future Connect Settings", "field": field})
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Leave Type", {"name": ("in", NEW)})
		for name in EXISTING:
			_leave_type(name, is_lwp=1 if name == LWP else 0)
			_reset(name)
		frappe.db.set_single_value(
			"Future Connect Settings",
			{
				"cl_leave_type": CL,
				"sl_leave_type": SL,
				"el_leave_type": EL,
				"dot_leave_type": DOT,
				"comp_off_leave_type": COMP,
				"lwp_leave_type": LWP,
				"marriage_leave_type": MARRIAGE,
				"bereavement_leave_type": BEREAVEMENT,
				"paternity_leave_type": PATERNITY,
				"maternity_leave_type": MATERNITY,
				"el_max_days": 7,
				"comp_off_valid_days": 60,
				"joiner_cutoff_day": 15,
				"el_auto_credit": 0,
				leave_policy.APPLIED_FIELD: None,
			},
		)
		clear_settings_cache()

	def tearDown(self):
		frappe.set_user("Administrator")
		clear_settings_cache()


class TestApplyPolicyDefaults(_Base):
	def _value(self, name, field):
		return frappe.db.get_value("Leave Type", name, field)

	def test_dry_run_changes_nothing(self):
		before = _snapshot()
		comments = frappe.db.count("Comment", {"reference_doctype": "Future Connect Settings"})
		result = leave_policy.apply_policy_defaults(dry_run=1)
		self.assertTrue(result["dry_run"])
		self.assertEqual(_snapshot(), before)
		for name in NEW:
			self.assertFalse(frappe.db.exists("Leave Type", name))
		self.assertEqual(
			frappe.db.count("Comment", {"reference_doctype": "Future Connect Settings"}), comments
		)
		# it says what it would do
		changes = {(c["doctype"], c["name"], c.get("field")): c for c in result["changes"]}
		self.assertIn(("Leave Type", MARRIAGE, None), changes)  # created
		self.assertEqual(changes[("Leave Type", CL, "custom_max_days_per_month")]["new"], 2)
		self.assertEqual(
			changes[("Future Connect Settings", "Future Connect Settings", "el_max_days")]["new"], 0
		)
		# ruling LP-4: ticking Allowed in Notice Period switches the notice rule on site-wide
		self.assertTrue(
			any("serving notice" in note and "every leave type" in note for note in result["notes"])
		)

	def test_apply_sets_policy_defaults(self):
		result = leave_policy.apply_policy_defaults(dry_run=0)
		self.assertFalse(result["dry_run"])
		v = self._value
		for name in NEW:
			self.assertTrue(frappe.db.exists("Leave Type", name))
			self.assertEqual(cint(v(name, "is_lwp")), 0)
			self.assertEqual(cint(v(name, "custom_permanent_only")), 1)
			self.assertEqual(cint(v(name, "custom_backdate_limit_days")), 5)
		# CL
		self.assertEqual(flt(v(CL, "custom_max_days_per_month")), 2)
		self.assertEqual(cint(v(CL, "custom_min_notice_days")), 0)  # ruling LP-8: none on CL
		self.assertEqual(cint(v(CL, "custom_backdate_limit_days")), 5)
		# SL: exempt from the backdate limit, allowed in notice; no attachment rule (ruling LP-5)
		self.assertEqual(cint(v(SL, "custom_backdate_limit_days")), 0)
		self.assertEqual(cint(v(SL, "custom_allowed_in_notice")), 1)
		self.assertEqual(flt(v(SL, "custom_attachment_over_days")), 0)
		# EL
		self.assertEqual(cint(v(EL, "custom_permanent_only")), 1)
		self.assertEqual(cint(v(EL, "custom_min_service_months")), 12)
		self.assertEqual(flt(v(EL, "custom_min_days_per_application")), 3)
		self.assertEqual(flt(v(EL, "custom_max_days_per_application")), 0)
		self.assertEqual(cint(v(EL, "custom_min_notice_days")), 3)
		self.assertEqual(cint(v(EL, "is_carry_forward")), 1)
		self.assertEqual(flt(v(EL, "maximum_carry_forwarded_leaves")), 24)
		# DOT
		self.assertEqual(v(DOT, "custom_allowed_gender"), "Female")
		self.assertEqual(flt(v(DOT, "custom_max_days_per_month")), 1)
		self.assertEqual(cint(v(DOT, "custom_permanent_only")), 1)
		self.assertEqual(v(DOT, "custom_no_club_except"), SL)
		# Comp-off and LWP
		self.assertEqual(cint(v(COMP, "custom_allowed_in_notice")), 1)
		self.assertEqual(flt(v(LWP, "custom_max_days_per_year")), 20)
		# the new types
		self.assertEqual(flt(v(MARRIAGE, "custom_max_days_per_application")), 10)
		self.assertEqual(cint(v(MARRIAGE, "custom_max_applications_per_service")), 1)
		self.assertEqual(v(MARRIAGE, "custom_no_club_except"), "None")  # ruling LP-7
		self.assertEqual(flt(v(BEREAVEMENT, "custom_max_days_per_application")), 5)
		self.assertEqual(flt(v(BEREAVEMENT, "custom_max_days_per_event")), 5)
		self.assertEqual(cint(v(BEREAVEMENT, "custom_event_window_days")), 30)
		self.assertEqual(v(PATERNITY, "custom_allowed_gender"), "Male")
		self.assertEqual(flt(v(PATERNITY, "custom_max_days_per_application")), 7)
		self.assertEqual(flt(v(PATERNITY, "custom_max_days_per_event")), 7)
		self.assertEqual(cint(v(PATERNITY, "custom_event_window_days")), 120)
		self.assertEqual(v(MATERNITY, "custom_allowed_gender"), "Female")
		self.assertEqual(flt(v(MATERNITY, "custom_max_days_per_application")), 182)  # LP-15: 26 weeks
		# settings (ruling LP-5: el_max_days 0 = no maximum)
		settings = frappe.get_meta("Future Connect Settings")
		self.assertEqual(flt(frappe.db.get_single_value("Future Connect Settings", "el_max_days")), 0)
		self.assertEqual(
			cint(frappe.db.get_single_value("Future Connect Settings", "comp_off_valid_days")), 90
		)
		self.assertTrue(settings.has_field("regularisation_max_age_days"))
		self.assertEqual(
			cint(frappe.db.get_single_value("Future Connect Settings", "regularisation_max_age_days")), 3
		)
		# a comment on the settings records what changed
		comment = frappe.get_all(
			"Comment",
			{"reference_doctype": "Future Connect Settings", "comment_type": "Comment"},
			["content"],
			order_by="creation desc",
			limit=1,
		)
		self.assertIn("policy defaults", comment[0].content.lower())
		self.assertIn(MARRIAGE, comment[0].content)

	def test_apply_twice_same_result(self):
		leave_policy.apply_policy_defaults(dry_run=0)
		after_first = _snapshot()
		comments = frappe.db.count("Comment", {"reference_doctype": "Future Connect Settings"})
		again = leave_policy.apply_policy_defaults(dry_run=0)
		self.assertEqual(again["changes"], [])
		self.assertEqual(_snapshot(), after_first)
		self.assertEqual(
			frappe.db.count("Comment", {"reference_doctype": "Future Connect Settings"}), comments
		)
		self.assertEqual(leave_policy.apply_policy_defaults(dry_run=1)["changes"], [])

	def test_never_overwrites_hr_values(self):
		frappe.db.set_value(
			"Leave Type",
			CL,
			{"custom_max_days_per_month": 3, "custom_backdate_limit_days": 10},
		)
		frappe.db.set_value("Leave Type", EL, {"is_carry_forward": 1, "maximum_carry_forwarded_leaves": 10})
		frappe.db.set_value("Leave Type", DOT, "custom_no_club_except", "Casual Leave")
		_leave_type(MARRIAGE)
		frappe.db.set_value("Leave Type", MARRIAGE, "custom_max_days_per_application", 12)
		# settings: a value HR changed from the shipped default is kept
		frappe.db.set_single_value("Future Connect Settings", {"comp_off_valid_days": 120, "el_max_days": 10})
		clear_settings_cache()
		result = leave_policy.apply_policy_defaults(dry_run=0)
		self.assertEqual(
			cint(frappe.db.get_single_value("Future Connect Settings", "comp_off_valid_days")), 120
		)
		self.assertEqual(flt(frappe.db.get_single_value("Future Connect Settings", "el_max_days")), 10)
		self.assertEqual(flt(self._value(CL, "custom_max_days_per_month")), 3)
		self.assertEqual(cint(self._value(CL, "custom_backdate_limit_days")), 10)
		self.assertEqual(flt(self._value(EL, "maximum_carry_forwarded_leaves")), 10)
		self.assertEqual(self._value(DOT, "custom_no_club_except"), "Casual Leave")
		self.assertEqual(flt(self._value(MARRIAGE, "custom_max_days_per_application")), 12)
		# the blank ones beside them are still filled
		self.assertEqual(cint(self._value(EL, "custom_min_notice_days")), 3)
		self.assertEqual(cint(self._value(MARRIAGE, "custom_max_applications_per_service")), 1)
		touched = {(c["name"], c.get("field")) for c in result["changes"]}
		self.assertNotIn((CL, "custom_max_days_per_month"), touched)
		self.assertNotIn((MARRIAGE, None), touched)  # not created again

	def test_missing_mapped_type_is_skipped_with_a_note(self):
		"""Existing roles (CL, SL, EL, DOT, Comp-off, LWP) are never created: a missing one is reported."""
		missing = "Test LPD Missing"
		frappe.db.set_single_value("Future Connect Settings", "lwp_leave_type", missing)
		clear_settings_cache()
		result = leave_policy.apply_policy_defaults(dry_run=0)
		self.assertFalse(any(c["name"] == missing for c in result["changes"]))
		self.assertFalse(frappe.db.exists("Leave Type", missing))
		self.assertTrue(any(missing in note for note in result["notes"]))

	def test_hr_cleared_default_is_not_refilled(self):
		"""Ruling LP-10: a default the action applied and HR then turned off stays off."""
		leave_policy.apply_policy_defaults(dry_run=0)
		self.assertEqual(cint(self._value(SL, "custom_allowed_in_notice")), 1)
		frappe.db.set_value("Leave Type", SL, "custom_allowed_in_notice", 0)  # HR: no rule
		frappe.db.set_value("Leave Type", CL, "custom_backdate_limit_days", 0)
		frappe.db.set_single_value("Future Connect Settings", "comp_off_valid_days", 60)
		clear_settings_cache()
		preview = leave_policy.apply_policy_defaults(dry_run=1)
		self.assertEqual(preview["changes"], [])
		kept = {(k["name"], k["field"]): k for k in preview["kept"]}
		self.assertEqual(kept[(SL, "custom_allowed_in_notice")]["status"], "kept (HR value)")
		self.assertIn((CL, "custom_backdate_limit_days"), kept)
		self.assertIn(("Future Connect Settings", "comp_off_valid_days"), kept)
		again = leave_policy.apply_policy_defaults(dry_run=0)
		self.assertEqual(again["changes"], [])
		self.assertEqual(cint(self._value(SL, "custom_allowed_in_notice")), 0)
		self.assertEqual(cint(self._value(CL, "custom_backdate_limit_days")), 0)
		self.assertEqual(
			cint(frappe.db.get_single_value("Future Connect Settings", "comp_off_valid_days")), 60
		)
		# a created leave type HR deleted is not created again
		frappe.db.delete("Leave Type", {"name": MATERNITY})
		self.assertEqual(leave_policy.apply_policy_defaults(dry_run=0)["changes"], [])
		self.assertFalse(frappe.db.exists("Leave Type", MATERNITY))

	def _permanent_note(self, notes):
		return next(note for note in notes if "permanent today" in note)

	def test_dry_run_counts_permanent_employees_under_both_rules(self):
		"""Ruling LP-14: HR sees how many active employees each Permanent Employee Rule makes permanent
		(and how many of them are female, for DOT Leave) before choosing one."""
		frappe.db.set_single_value("Future Connect Settings", "permanent_employment_types", "Full-time")
		clear_settings_cache()
		before = leave_policy.permanent_counts()
		yesterday = frappe.utils.add_days(frappe.utils.nowdate(), -1)
		_employee("Confirmed", "2020-01-01", final_confirmation_date=yesterday, employment_type="Contract")
		_employee("Typed", "2020-01-01", employment_type="Full-time", gender="Male")
		_employee("Later", "2020-01-01", final_confirmation_date=frappe.utils.add_days(yesterday, 30))
		_employee(
			"Left", "2020-01-01", final_confirmation_date=yesterday, status="Left", relieving_date=yesterday
		)
		after = leave_policy.permanent_counts()
		by_date, by_type = leave_rules.CONFIRMATION_DATE, leave_rules.EMPLOYMENT_TYPE
		self.assertEqual(after[by_date]["total"], before[by_date]["total"] + 1)
		self.assertEqual(after[by_date]["female"], before[by_date]["female"] + 1)
		self.assertEqual(after[by_type]["total"], before[by_type]["total"] + 1)
		self.assertEqual(after[by_type]["female"], before[by_type]["female"])
		for dry_run in (1, 0):
			note = self._permanent_note(leave_policy.apply_policy_defaults(dry_run=dry_run)["notes"])
			self.assertIn(f"{after[by_date]['total']} under Confirmation Date", note)
			self.assertIn(f"({after[by_date]['female']} female", note)
			self.assertIn(f"{after[by_type]['total']} under Employment Type (Full-time)", note)
			self.assertIn(f"({after[by_type]['female']} female)", note)

	def test_notes_say_new_leave_types_need_an_allocation(self):
		for dry_run in (1, 0):
			notes = leave_policy.apply_policy_defaults(dry_run=dry_run)["notes"]
			note = next(n for n in notes if "not offered in the apps" in n)
			self.assertIn(f"Allocate {MARRIAGE} / {BEREAVEMENT} / {PATERNITY} / {MATERNITY}", note)
			self.assertIn("(Leave Policy or Leave Allocation)", note)

	def test_hr_manager_may_apply(self):
		user = "lpd.hrmanager@alnoor.test"
		if not frappe.db.exists("User", user):
			doc = frappe.get_doc(
				{"doctype": "User", "email": user, "first_name": "LPD", "send_welcome_email": 0}
			)
			doc.insert(ignore_permissions=True)
			doc.add_roles("HR Manager")
		self.addCleanup(frappe.delete_doc, "User", user, force=True, ignore_permissions=True)
		frappe.set_user(user)
		self.assertTrue(leave_policy.apply_policy_defaults(dry_run=1)["changes"])
		self.assertTrue(leave_policy.apply_policy_defaults(dry_run=0)["changes"])
		frappe.set_user("Administrator")
		self.assertTrue(frappe.db.exists("Leave Type", MARRIAGE))
		self.assertEqual(leave_policy.apply_policy_defaults(dry_run=1)["changes"], [])

	def test_only_hr_may_apply(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaises(frappe.PermissionError):
			leave_policy.apply_policy_defaults(dry_run=1)
		frappe.set_user(seed.HR_USER)  # HR User, not HR Manager
		with self.assertRaises(frappe.PermissionError):
			leave_policy.apply_policy_defaults(dry_run=1)


class TestEarnedLeaveCredit(_Base):
	def setUp(self):
		super().setUp()
		frappe.db.set_single_value(
			"Future Connect Settings", {"el_auto_credit": 1, "permanent_rule": leave_rules.CONFIRMATION_DATE}
		)
		clear_settings_cache()

	def _confirmed(self, first, joining, **kw):
		"""An employee confirmed (permanent) from the day they joined, unless kw says otherwise."""
		kw.setdefault("final_confirmation_date", joining)
		return _employee(first, joining, **kw)

	def _allocations(self, employee):
		return frappe.get_all(
			"Leave Allocation",
			{"employee": employee, "leave_type": EL, "docstatus": 1},
			["new_leaves_allocated", "from_date", "to_date", "description"],
			order_by="from_date asc",
		)

	def test_anniversary_examples(self):
		"""Policy 6.8: months left in the leave year, the anniversary month counted only up to the joiner
		cutoff day (15)."""
		july = self._confirmed("July", "2026-07-15")
		may = self._confirmed("May", "2026-05-01")
		december = self._confirmed("Dec", "2026-12-17")
		leave_policy.credit_earned_leave(date(2027, 7, 15))
		rows = self._allocations(july)
		self.assertEqual(len(rows), 1)
		self.assertEqual(flt(rows[0].new_leaves_allocated), 6)
		self.assertEqual((rows[0].from_date, rows[0].to_date), (date(2027, 7, 15), date(2027, 12, 31)))
		self.assertEqual(self._allocations(may), [])  # not its anniversary
		leave_policy.credit_earned_leave(date(2027, 5, 1))
		self.assertEqual([flt(r.new_leaves_allocated) for r in self._allocations(may)], [8])
		leave_policy.credit_earned_leave(date(2027, 12, 17))
		self.assertEqual(self._allocations(december), [])  # 0 months left: nothing credited
		self.assertEqual(len(self._allocations(july)), 1)

	def test_january_first_credit(self):
		long_serving = self._confirmed("Long", "2026-07-15")
		short = self._confirmed("Short", "2027-06-01")
		on_new_year = self._confirmed("Newyear", "2027-01-01")  # first anniversary is 1 January itself
		leave_policy.credit_earned_leave(date(2028, 1, 1))
		rows = self._allocations(long_serving)
		self.assertEqual([flt(r.new_leaves_allocated) for r in rows], [12])
		self.assertEqual((rows[0].from_date, rows[0].to_date), (date(2028, 1, 1), date(2028, 12, 31)))
		self.assertEqual(self._allocations(short), [])
		# one credit of 12, not an anniversary credit as well
		self.assertEqual([flt(r.new_leaves_allocated) for r in self._allocations(on_new_year)], [12])

	def test_el_credit_idempotent(self):
		july = self._confirmed("Twice", "2026-07-15")
		long_serving = self._confirmed("Twicelong", "2025-03-01")
		self.assertGreaterEqual(leave_policy.credit_earned_leave(date(2027, 7, 15))["created"], 1)
		self.assertEqual(leave_policy.credit_earned_leave(date(2027, 7, 15))["created"], 0)
		self.assertEqual(len(self._allocations(july)), 1)
		leave_policy.credit_earned_leave(date(2028, 1, 1))
		leave_policy.credit_earned_leave(date(2028, 1, 1))
		self.assertEqual(
			len([r for r in self._allocations(long_serving) if r.from_date == date(2028, 1, 1)]), 1
		)
		self.assertEqual(len([r for r in self._allocations(july) if r.from_date == date(2028, 1, 1)]), 1)

	def test_job_off_by_default_does_nothing(self):
		meta = frappe.get_meta("Future Connect Settings")
		self.assertEqual(cint(meta.get_field("el_auto_credit").default), 0)
		self.assertIn(
			"future.mobile.connect.leave_policy.credit_earned_leave",
			frappe.get_hooks("scheduler_events")["daily"],
		)
		frappe.db.set_single_value("Future Connect Settings", "el_auto_credit", 0)
		clear_settings_cache()
		july = self._confirmed("Off", "2026-07-15")
		self.assertEqual(leave_policy.credit_earned_leave(date(2027, 7, 15))["created"], 0)
		self.assertEqual(leave_policy.credit_earned_leave(date(2028, 1, 1))["created"], 0)
		self.assertEqual(self._allocations(july), [])

	def test_catch_up_three_days_after_anniversary(self):
		"""Ruling LP-9: a missed anniversary is credited from its own date."""
		july = self._confirmed("Late", "2026-07-15")
		self.assertGreaterEqual(leave_policy.credit_earned_leave(date(2027, 7, 18))["created"], 1)
		rows = self._allocations(july)
		self.assertEqual([flt(r.new_leaves_allocated) for r in rows], [6])
		self.assertEqual((rows[0].from_date, rows[0].to_date), (date(2027, 7, 15), date(2027, 12, 31)))
		# the next days' runs see it is done: two runs, one allocation
		leave_policy.credit_earned_leave(date(2027, 7, 19))
		leave_policy.credit_earned_leave(date(2027, 7, 20))
		self.assertEqual(len(self._allocations(july)), 1)

	def test_no_catch_up_after_thirty_days(self):
		july = self._confirmed("Toolate", "2026-07-15")
		leave_policy.credit_earned_leave(date(2027, 8, 15))  # 31 days after
		self.assertEqual(self._allocations(july), [])
		leave_policy.credit_earned_leave(date(2027, 8, 14))  # 30 days after: today-30 < date is false
		self.assertEqual(self._allocations(july), [])
		leave_policy.credit_earned_leave(date(2027, 8, 13))  # 29 days after: still caught up
		self.assertEqual(len(self._allocations(july)), 1)

	def test_january_first_missed_by_two_days(self):
		long_serving = self._confirmed("Lateyear", "2026-03-01")
		leave_policy.credit_earned_leave(date(2028, 1, 3))
		rows = self._allocations(long_serving)
		self.assertEqual([flt(r.new_leaves_allocated) for r in rows], [12])
		self.assertEqual((rows[0].from_date, rows[0].to_date), (date(2028, 1, 1), date(2028, 12, 31)))
		leave_policy.credit_earned_leave(date(2028, 1, 4))
		self.assertEqual(len(self._allocations(long_serving)), 1)
		# 1 January is out of the window from 31 January on
		frappe.db.delete("Leave Allocation", {"employee": long_serving})
		leave_policy.credit_earned_leave(date(2028, 1, 31))
		self.assertEqual(self._allocations(long_serving), [])

	def test_blank_el_type_and_missing_joining_date_are_logged(self):
		frappe.db.set_single_value("Future Connect Settings", "el_leave_type", None)
		clear_settings_cache()
		errors = frappe.db.count("Error Log")
		self.addCleanup(
			frappe.db.delete,
			"Error Log",
			{"method": "Earned Leave credit skipped", "creation": (">=", frappe.utils.now_datetime())},
		)
		self.assertEqual(leave_policy.credit_earned_leave(date(2027, 7, 15))["created"], 0)
		self.assertEqual(frappe.db.count("Error Log"), errors + 1)
		frappe.db.set_single_value("Future Connect Settings", "el_leave_type", EL)
		clear_settings_cache()
		no_joining = self._confirmed("Nodoj", "2026-07-15")
		frappe.db.set_value("Employee", no_joining, "date_of_joining", None)
		result = leave_policy.credit_earned_leave(date(2027, 7, 15))
		self.assertGreaterEqual(result["skipped_no_joining_date"], 1)
		self.assertEqual(self._allocations(no_joining), [])

	def test_consultants_are_not_credited(self):
		"""Ruling LP-12: Earned Leave is for staff; consultants have their MCO leave."""
		consultant = self._confirmed("Consultant", "2026-07-15")
		frappe.db.set_value("Employee", consultant, "custom_payroll_group", consultant_group())
		result = leave_policy.credit_earned_leave(date(2027, 7, 15))
		self.assertEqual(self._allocations(consultant), [])
		self.assertGreaterEqual(result["skipped_consultant"], 1)
		leave_policy.credit_earned_leave(date(2028, 1, 1))
		self.assertEqual(self._allocations(consultant), [])

	def test_not_permanent_on_the_credit_date_is_not_credited(self):
		"""Ruling LP-12: permanent (by the Permanent Employee Rule) on the day of the credit."""
		late = self._confirmed("Lateconf", "2026-07-15", final_confirmation_date="2027-08-01")
		never = self._confirmed("Neverconf", "2026-07-15", final_confirmation_date=None)
		result = leave_policy.credit_earned_leave(date(2027, 7, 15))
		self.assertEqual(self._allocations(late), [])
		self.assertEqual(self._allocations(never), [])
		self.assertGreaterEqual(result["skipped_not_permanent"], 2)
		# permanent by 1 January: the year's credit is given
		leave_policy.credit_earned_leave(date(2028, 1, 1))
		self.assertEqual([flt(r.new_leaves_allocated) for r in self._allocations(late)], [12])
		self.assertEqual(self._allocations(never), [])

	def test_employment_type_rule_decides_permanent(self):
		frappe.db.set_single_value(
			"Future Connect Settings",
			{"permanent_rule": leave_rules.EMPLOYMENT_TYPE, "permanent_employment_types": "Full-time"},
		)
		clear_settings_cache()
		permanent = self._confirmed("Typeperm", "2026-07-15", employment_type="Full-time")
		contract = self._confirmed("Typecontract", "2026-07-15", employment_type="Contract")
		leave_policy.credit_earned_leave(date(2027, 7, 15))
		self.assertEqual([flt(r.new_leaves_allocated) for r in self._allocations(permanent)], [6])
		self.assertEqual(self._allocations(contract), [])

	def test_skips_are_counted_and_logged(self):
		consultant = self._confirmed("Logcons", "2026-07-15")
		frappe.db.set_value("Employee", consultant, "custom_payroll_group", consultant_group())
		self._confirmed("Lognotperm", "2026-07-15", final_confirmation_date=None)
		with mock.patch.object(leave_policy.frappe, "logger") as logger:
			result = leave_policy.credit_earned_leave(date(2027, 7, 15))
		message = logger.return_value.warning.call_args[0][0]
		self.assertIn(f"{result['skipped_consultant']} consultant(s)", message)
		self.assertIn(f"{result['skipped_not_permanent']} not permanent", message)
		self.assertGreaterEqual(result["skipped_consultant"], 1)
		self.assertGreaterEqual(result["skipped_not_permanent"], 1)
