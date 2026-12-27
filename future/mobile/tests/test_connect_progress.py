"""Approval progress for the applicant (Task 6): steps, pending_with, the next-level notification
and the bootstrap's team_size. Levels are fatma's HR Admin and Team Lead (test users, deleted
afterwards) and her Reporting Manager (the seed manager)."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.api.v1 import approvals, leave, requests
from future.mobile.connect import chain, home, progress
from future.mobile.connect.context import clear_settings_cache
from future.mobile.connect.fields import ensure_connect_fields
from future.mobile.custom_fields import ensure_property_setters
from future.mobile.tests.seed import (
	EMPLOYEE_USER,
	MANAGER_USER,
	RestoreConnectSettings,
	drop_level_employees,
	level_employee,
	run,
)
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_attendance_requests import clean_requests
from future.mobile.tests.test_leave import _free_week

ADMIN = "prog.admin@alnoor.test"
LEAD = "prog.lead@alnoor.test"
CHAIN_FIELDS = ("custom_approval_level_1", "custom_approval_level_2", "reports_to", "leave_approver", "expense_approver")
SETTING = "notify_applicant_on_next_level"


class TestConnectProgress(RestoreConnectSettings, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		ensure_connect_fields()
		ensure_property_setters()
		cls.monday = _free_week(cls.seed)
		_ensure_user(ADMIN, "Aisha", ["Employee"])
		_ensure_user(LEAD, "Lateef", ["Employee"])
		cls.employee = cls.seed["employee"]
		cls.original = frappe.db.get_value("Employee", cls.employee, CHAIN_FIELDS, as_dict=True)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		drop_level_employees((ADMIN, LEAD))
		for user in (ADMIN, LEAD):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.db.set_value(
			"Employee",
			self.employee,
			{"custom_approval_level_1": level_employee(ADMIN), "custom_approval_level_2": level_employee(LEAD), "reports_to": self.seed["manager"]},
		)
		frappe.db.set_single_value("Future Connect Settings", SETTING, 1)
		clear_settings_cache()

	def tearDown(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.db.set_value("Employee", self.employee, dict(self.original))
		clear_settings_cache()

	def _clean(self):
		for name in frappe.get_all("Leave Application", {"employee": self.employee}, pluck="name"):
			frappe.db.delete("Attendance", {"leave_application": name})
			for doctype, field in (
				("Comment", "reference_name"),
				("Version", "docname"),
				("Leave Ledger Entry", "transaction_name"),
				("PWA Notification", "reference_document_name"),
				("DocShare", "share_name"),
			):
				frappe.db.delete(doctype, {field: name})
			frappe.db.delete("Leave Application", name)
		clean_requests([self.employee])

	def _apply(self):
		frappe.set_user(EMPLOYEE_USER)
		day = str(self.monday)
		name = leave.apply("Annual Leave", day, day, reason="Family visit")["name"]
		frappe.set_user("Administrator")
		return name

	def _act(self, user, name, decision="approve", reason=""):
		frappe.set_user(user)
		try:
			return approvals.act("leave", name, decision, reason=reason)
		finally:
			frappe.set_user("Administrator")

	def _detail(self, name):
		frappe.set_user(EMPLOYEE_USER)
		try:
			return requests.get("leave", name)
		finally:
			frappe.set_user("Administrator")

	def _full_name(self, user):
		return frappe.db.get_value("User", user, "full_name")

	def test_progress_chain(self):
		name = self._apply()
		self._act(ADMIN, name)
		doc = frappe.get_doc("Leave Application", name)
		steps = progress.steps(doc, "Leave Application")
		self.assertEqual(
			[(s["level"], s["label"], s["status"]) for s in steps],
			[(1, "Approval Level 1", "approved"), (2, "Approval Level 2", "current"), (3, "Reporting Manager", "waiting")],
		)
		self.assertEqual(steps[1]["name"], self._full_name(LEAD))
		self.assertTrue(steps[0]["at"])
		self.assertIsNone(steps[1]["at"])
		self.assertEqual(
			progress.pending_with(doc, "Leave Application"),
			{"name": self._full_name(LEAD), "label": "Approval Level 2", "level": 2, "of": 3},
		)
		self.assertEqual(self._detail(name)["progress"], steps)

	def test_approval_get_has_level_progress(self):
		name = self._apply()
		self._act(ADMIN, name)
		frappe.set_user(LEAD)
		try:
			detail = approvals.get("leave", name)
		finally:
			frappe.set_user("Administrator")
		steps = detail["progress"]
		self.assertEqual(
			steps, progress.steps(frappe.get_doc("Leave Application", name), "Leave Application")
		)
		self.assertEqual([s["level"] for s in steps], [1, 2, 3])
		self.assertEqual(steps[0]["status"], "approved")
		self.assertEqual(steps[0]["name"], self._full_name(ADMIN))
		self.assertTrue(steps[0]["at"])
		self.assertEqual(steps[1]["status"], "current")

	def test_progress_rejected(self):
		name = self._apply()
		self._act(ADMIN, name)
		self._act(LEAD, name, "reject", "Peak season")
		doc = frappe.get_doc("Leave Application", name)
		steps = progress.steps(doc, "Leave Application")
		self.assertEqual([s["status"] for s in steps], ["approved", "rejected", "waiting"])
		self.assertEqual(steps[1]["remark"], "Peak season")
		self.assertIsNone(steps[0]["remark"])
		self.assertIsNone(progress.pending_with(doc, "Leave Application"))

	def test_progress_single_approver(self):
		frappe.db.set_value("Employee", self.employee, {"custom_approval_level_1": None, "custom_approval_level_2": None})
		name = self._apply()
		doc = frappe.get_doc("Leave Application", name)
		self.assertFalse(chain.is_chain_doc(doc))
		steps = progress.steps(doc, "Leave Application")
		self.assertEqual(len(steps), 1)
		self.assertEqual((steps[0]["label"], steps[0]["status"]), ("Approver", "current"))
		pending = progress.pending_with(doc, "Leave Application")
		self.assertEqual((pending["label"], pending["level"], pending["of"]), ("Approver", 1, 1))
		self.assertTrue(doc.leave_approver)
		self.assertEqual(pending["name"], self._full_name(doc.leave_approver))

	def test_mine_rows_have_pending_with(self):
		name = self._apply()
		frappe.set_user(EMPLOYEE_USER)
		real = frappe.get_all
		with patch.object(frappe, "get_all", side_effect=real) as spy:
			rows = requests.mine("leave")
		frappe.set_user("Administrator")
		user_lookups = [c for c in spy.call_args_list if c.args and c.args[0] == "User"]
		self.assertEqual(len(user_lookups), 1)  # the page's names are batched
		row = next(r for r in rows if r["name"] == name)
		self.assertEqual(
			row["pending_with"],
			{"name": self._full_name(ADMIN), "label": "Approval Level 1", "level": 1, "of": 3},
		)
		self._act(ADMIN, name)
		self._act(LEAD, name)
		self._act(MANAGER_USER, name)
		frappe.set_user(EMPLOYEE_USER)
		rows = requests.mine("leave")
		frappe.set_user("Administrator")
		self.assertIsNone(next(r for r in rows if r["name"] == name)["pending_with"])

	def _next_level_notes(self, name):
		return frappe.get_all(
			"PWA Notification",
			filters={"reference_document_name": name, "to_user": EMPLOYEE_USER},
			pluck="message",
		)

	def test_applicant_notified_on_next_level(self):
		name = self._apply()
		self._act(ADMIN, name)
		expected = (
			f"Approved by {self._full_name(ADMIN)} (Approval Level 1); now with {self._full_name(LEAD)} (Approval Level 2)."
		)
		self.assertIn(expected, self._next_level_notes(name))

	def test_applicant_not_notified_when_setting_off(self):
		frappe.db.set_single_value("Future Connect Settings", SETTING, 0)
		clear_settings_cache()
		name = self._apply()
		self._act(ADMIN, name)
		self.assertFalse([m for m in self._next_level_notes(name) if m.startswith("Approved by")])

	def test_bootstrap_team_size(self):
		frappe.set_user(MANAGER_USER)
		manager_size = home.bootstrap()["team_size"]
		frappe.set_user(EMPLOYEE_USER)
		employee_size = home.bootstrap()["team_size"]
		frappe.set_user("Administrator")
		self.assertGreaterEqual(manager_size, 1)
		self.assertEqual(employee_size, 0)

	def test_remark_is_the_rejection_reason_not_a_later_comment(self):
		name = self._apply()
		self._act(ADMIN, name)
		self._act(LEAD, name, "reject", "X")
		frappe.get_doc("Leave Application", name).add_comment("Comment", "Y")
		steps = progress.steps(frappe.get_doc("Leave Application", name), "Leave Application")
		self.assertEqual(steps[1]["remark"], "X")

	def test_remark_of_an_older_entry_is_the_first_comment_after_it(self):
		name = self._apply()
		self._act(ADMIN, name)
		self._act(LEAD, name, "reject", "X")
		trail = json.loads(frappe.db.get_value("Leave Application", name, chain.TRAIL_FIELD))
		for entry in trail:
			entry.pop("reason", None)  # a trail written before reasons were kept
		frappe.db.set_value("Leave Application", name, chain.TRAIL_FIELD, json.dumps(trail))
		frappe.get_doc("Leave Application", name).add_comment("Comment", "Y")
		steps = progress.steps(frappe.get_doc("Leave Application", name), "Leave Application")
		self.assertEqual(steps[1]["remark"], "X")

	def test_rejected_outside_the_chain_marks_the_current_level(self):
		name = self._apply()
		self._act(ADMIN, name)
		frappe.db.set_value("Leave Application", name, "status", "Rejected")
		doc = frappe.get_doc("Leave Application", name)
		steps = progress.steps(doc, "Leave Application")
		self.assertEqual([s["status"] for s in steps], ["approved", "rejected", "waiting"])
		self.assertIsNone(progress.pending_with(doc, "Leave Application"))

	def test_failed_applicant_note_does_not_fail_the_approval(self):
		name = self._apply()
		real = frappe.get_doc

		def failing(*args, **kwargs):
			doc = real(*args, **kwargs)
			values = args[0] if args and isinstance(args[0], dict) else {}
			if values.get("doctype") == "PWA Notification" and values.get("to_user") == EMPLOYEE_USER:
				doc.insert = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("push down"))
			return doc

		with patch.object(frappe, "get_doc", side_effect=failing):
			self._act(ADMIN, name)
		self.assertEqual(frappe.db.get_value("Leave Application", name, chain.LEVEL_FIELD), 2)
