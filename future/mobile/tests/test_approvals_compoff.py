"""Comp-off approvals (the `compoff` request kind): the queue, deciding through the approval chain,
the applicant's own list and the approver's dashboard.

SELF is an employee whose user is APPLICANT; the chain is one level (CA). PLAIN has no
chain (HR decides). Everything created is deleted again: employees, users, the leave type, the holiday
list and each test's requests."""

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, nowdate

from future.mobile.api.v1 import approvals, requests
from future.mobile.connect import chain, compoff
from future.mobile.connect.context import clear_settings_cache
from future.mobile.connect.fields import ensure_connect_fields
from future.mobile.custom_fields import ensure_property_setters
from future.mobile.kinds import get_kind
from future.mobile.tests.seed import (
	COMPANY,
	RestoreConnectSettings,
	drop_level_employees,
	level_employee,
	run,
)
from future.mobile.tests.test_approvals import _ensure_user

DOCTYPE = "Compensatory Leave Request"
CA = "compoff.approver@alnoor.test"
OTHER = "compoff.other@alnoor.test"
HR = "compoff.hr@alnoor.test"
APPLICANT = "compoff.self@alnoor.test"
LEAVE_TYPE = "Compoff Kind Test Type"
HOLIDAY_LIST = "Compoff Kind Test List"


def _sunday() -> str:
	"""The latest Sunday before today (a week off in the test holiday list)."""
	today = getdate(nowdate())
	return str(add_days(today, -(((today.weekday() + 1) % 7) or 7)))


class TestApprovalsCompoff(RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.seed = run()
		ensure_connect_fields()
		ensure_property_setters()
		cls.day = _sunday()
		_ensure_user(CA, "Compoff Approver", ["Employee"])
		_ensure_user(OTHER, "Compoff Other", ["Employee"])
		_ensure_user(HR, "Compoff Hr", ["Employee", "HR Manager"])
		_ensure_user(APPLICANT, "Compoff Applicant", ["Employee"])
		if not frappe.db.exists("Leave Type", LEAVE_TYPE):
			frappe.get_doc(
				{
					"doctype": "Leave Type",
					"leave_type_name": LEAVE_TYPE,
					"is_carry_forward": 1,
					"is_compensatory": 1,
				}
			).insert(ignore_permissions=True)
		frappe.db.set_single_value(
			"Future Connect Settings", {"comp_off_leave_type": LEAVE_TYPE, "comp_off_valid_days": 60}
		)
		clear_settings_cache()
		frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": HOLIDAY_LIST,
				"from_date": add_days(cls.day, -30),
				"to_date": add_days(cls.day, 30),
				"holidays": [{"holiday_date": cls.day, "description": "Compoff kind test"}],
			}
		).insert(ignore_permissions=True)
		cls.self_employee = cls._employee(
			"Self", user_id=APPLICANT, custom_approval_level_1=level_employee(CA)
		)
		cls.plain_employee = cls._employee("Plain")
		frappe.db.commit()

	@classmethod
	def _employee(cls, last_name, **values) -> str:
		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"custom_payroll_group": "Staff",
				"first_name": "Compoff",
				"last_name": last_name,
				"gender": "Female",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"company": COMPANY,
				"status": "Active",
				"holiday_list": HOLIDAY_LIST,
				**values,
			}
		).insert(ignore_permissions=True)
		assignment = frappe.new_doc("Holiday List Assignment")
		assignment.update(
			{
				"applicable_for": "Employee",
				"assigned_to": employee.name,
				"employee_company": COMPANY,
				"holiday_list": HOLIDAY_LIST,
				"from_date": add_days(cls.day, -30),
			}
		)
		assignment.insert(ignore_permissions=True)
		assignment.submit()
		frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": employee.name,
				"attendance_date": cls.day,
				"status": "Present",
				"company": COMPANY,
			}
		).submit()
		return employee.name

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls._remove_requests()
		for name in frappe.get_all("Holiday List Assignment", {"holiday_list": HOLIDAY_LIST}, pluck="name"):
			frappe.db.set_value("Holiday List Assignment", name, "docstatus", 2)
			frappe.delete_doc("Holiday List Assignment", name, force=True, ignore_permissions=True)
		super().tearDownClass()  # deletes the employees (and their attendance)
		frappe.delete_doc("Holiday List", HOLIDAY_LIST, force=1, ignore_permissions=True)
		frappe.delete_doc("Leave Type", LEAVE_TYPE, force=1, ignore_permissions=True)
		drop_level_employees((CA, OTHER))
		for user in (CA, OTHER, HR, APPLICANT):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		frappe.db.commit()

	@classmethod
	def _remove_requests(cls):
		employees = [cls.self_employee, cls.plain_employee]
		names = frappe.get_all(DOCTYPE, {"employee": ("in", employees)}, pluck="name")
		for doctype in ("Leave Ledger Entry", "Leave Allocation"):
			frappe.db.delete(doctype, {"employee": ("in", employees)})
		frappe.db.delete(DOCTYPE, {"name": ("in", names)})
		for doctype, field in (
			("Comment", "reference_name"),
			("Version", "docname"),
			("PWA Notification", "reference_document_name"),
			("DocShare", "share_name"),
		):
			frappe.db.delete(doctype, {field: ("in", names)})
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self._remove_requests()

	def tearDown(self):
		frappe.set_user("Administrator")
		self._remove_requests()

	def _request(self, employee: str, reason="Covered the stock count") -> str:
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"employee": employee,
				"leave_type": LEAVE_TYPE,
				"work_from_date": self.day,
				"work_end_date": self.day,
				"reason": reason,
			}
		).insert(ignore_permissions=True)
		return doc.name

	def _as(self, user, fn, *args, **kwargs):
		frappe.set_user(user)
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	# --- queue

	def test_queue_for_current_approver_only(self):
		name = self._request(self.self_employee)
		rows = self._as(CA, approvals.queue, "compoff")
		self.assertEqual([r["name"] for r in rows], [name])
		row = rows[0]
		self.assertEqual(row["kind"], "compoff")
		self.assertEqual(row["title"], "Covered the stock count")
		self.assertEqual((row["from_date"], row["to_date"], row["days"]), (self.day, self.day, 1))
		self.assertEqual(row["reason"], "Covered the stock count")
		self.assertEqual(self._as(OTHER, approvals.queue, "compoff"), [])
		self.assertNotIn("compoff", self._as(OTHER, approvals.counts))

	def test_hr_queue_holds_requests_outside_the_chain(self):
		plain = self._request(self.plain_employee)
		chained = self._request(self.self_employee)
		names = [r["name"] for r in self._as(HR, approvals.queue, "compoff")]
		self.assertIn(plain, names)
		self.assertNotIn(chained, names)  # held by CA at level 1

	def test_half_day_counts_half(self):
		name = self._request(self.self_employee)
		frappe.db.set_value(DOCTYPE, name, {"half_day": 1, "half_day_date": self.day})
		self.assertEqual(self._as(CA, approvals.queue, "compoff")[0]["days"], 0.5)

	def test_counts_include_compoff_for_an_approver(self):
		self._request(self.self_employee)
		counts = self._as(CA, approvals.counts)
		self.assertEqual(counts["compoff"], 1)

	# --- deciding

	def test_approve_submits_and_grants(self):
		name = self._request(self.self_employee)
		result = self._as(CA, approvals.act, "compoff", name, "approve")
		self.assertEqual(result["status"], "Approved")
		values = frappe.db.get_value(DOCTYPE, name, ["docstatus", "leave_allocation"], as_dict=True)
		self.assertEqual(values.docstatus, 1)
		self.assertTrue(values.leave_allocation)
		self.assertEqual(self._as(CA, approvals.queue, "compoff"), [])

	def test_reject_sets_flag_and_reason(self):
		name = self._request(self.self_employee)
		with self.assertRaises(frappe.ValidationError):
			self._as(CA, approvals.act, "compoff", name, "reject", "")
		result = self._as(CA, approvals.act, "compoff", name, "reject", "Not a holiday duty")
		self.assertEqual(result["status"], "Rejected")
		values = frappe.db.get_value(DOCTYPE, name, ["docstatus", chain.CLR_REJECTED_FIELD], as_dict=True)
		self.assertEqual((values.docstatus, values.custom_rejected), (0, 1))
		comments = frappe.get_all(
			"Comment", {"reference_doctype": DOCTYPE, "reference_name": name}, pluck="content"
		)
		self.assertIn("Not a holiday duty", " ".join(comments))
		self.assertEqual(self._as(CA, approvals.queue, "compoff"), [])

	def test_hr_decides_a_request_outside_the_chain(self):
		name = self._request(self.plain_employee)
		self.assertEqual(self._as(HR, approvals.act, "compoff", name, "approve")["status"], "Approved")

	def test_self_decision_refused(self):
		name = self._request(self.self_employee)
		for fn, args in ((approvals.act, ("approve",)), (approvals.get, ())):
			with self.assertRaises(frappe.PermissionError):
				self._as(APPLICANT, fn, "compoff", name, *args)
		doc = frappe._dict(frappe.db.get_value(DOCTYPE, name, ["name", "employee"], as_dict=True))
		kind = get_kind("compoff")
		frappe.set_user(APPLICANT)
		try:
			self.assertTrue(kind.self_decision_blocked(doc, "approve"))
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "docstatus"), 0)

	def test_other_user_cannot_decide(self):
		name = self._request(self.self_employee)
		with self.assertRaises(frappe.PermissionError):
			self._as(OTHER, approvals.act, "compoff", name, "approve")

	def test_get_shows_work_date_and_reason(self):
		name = self._request(self.self_employee)
		detail = self._as(CA, approvals.get, "compoff", name)
		self.assertEqual(detail["kind"], "compoff")
		self.assertEqual((detail["from_date"], detail["to_date"]), (self.day, self.day))
		self.assertEqual(detail["reason"], "Covered the stock count")
		self.assertEqual(detail["status"], "Open")
		self.assertEqual(sorted(detail["actions"]), ["approve", "reject"])

	# --- the applicant

	def test_requests_mine_lists_own_with_pending_with(self):
		name = self._as(APPLICANT, compoff.request, self.day, "Covered the stock count")["name"]
		rows = self._as(APPLICANT, requests.mine, "compoff")
		self.assertEqual([r["name"] for r in rows], [name])
		self.assertEqual(rows[0]["status"], "Open")
		self.assertEqual(rows[0]["pending_with"]["name"], "Compoff Approver")
		self.assertEqual((rows[0]["pending_with"]["level"], rows[0]["pending_with"]["of"]), (1, 1))
		detail = self._as(APPLICANT, requests.get, "compoff", name)
		self.assertEqual(detail["progress"][0]["status"], "current")
		self.assertFalse(detail["can_withdraw"])
		self._as(CA, approvals.act, "compoff", name, "approve")
		rows = self._as(APPLICANT, requests.mine, "compoff", "Approved")
		self.assertEqual((rows[0]["status"], rows[0]["pending_with"]), ("Approved", None))

	# --- dashboard

	def test_dashboard_counts_compoff_decisions(self):
		name = self._request(self.self_employee)
		self._as(CA, approvals.act, "compoff", name, "approve")
		result = self._as(CA, approvals.dashboard)
		self.assertEqual((result["approved"], result["rejected"]), (1, 0))
		self.assertEqual(result["pending"]["compoff"], 0)

	def test_dashboard_counts_compoff_rejection(self):
		name = self._request(self.self_employee)
		self._as(CA, approvals.act, "compoff", name, "reject", "Not worked")
		result = self._as(CA, approvals.dashboard)
		self.assertEqual((result["approved"], result["rejected"]), (0, 1))
		self.assertEqual(result["pending"]["compoff"], 0)
