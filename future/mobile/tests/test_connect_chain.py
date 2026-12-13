"""Edfuture's approval chain (Task 6): HR Admin -> Team Lead -> Reporting Manager.

fatma (seed employee, reports to salim) gets an HR Admin and a Team Lead; each test sets the levels
it needs. Requests go through the app's own create and approvals.act, the desk through
chain.decide_from_desk and plain saves."""

import json

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.api.v1 import approvals, expense, leave
from future.mobile.connect import chain
from future.mobile.connect.fields import ensure_connect_fields
from future.mobile.custom_fields import ensure_property_setters
from future.mobile.tests.seed import EMPLOYEE_USER, MANAGER_USER, run
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_expense import fixture, item
from future.mobile.tests.test_expense_routing import clean_claims
from future.mobile.tests.test_leave import _free_week

ADMIN = "chain.admin@alnoor.test"
LEAD = "chain.lead@alnoor.test"
HR_MANAGER = "chain.hrm@alnoor.test"
CHAIN_FIELDS = ("custom_hr_admin", "custom_team_lead", "reports_to", "leave_approver", "expense_approver")
REASON_REQUIRED = "Please give a reason for rejecting."
NOT_APPROVER = "You are not the approver for this request."


class TestConnectChain(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		ensure_connect_fields()
		ensure_property_setters()
		cls.monday = _free_week(cls.seed)
		_ensure_user(ADMIN, "Aisha", ["Employee"])
		_ensure_user(LEAD, "Lateef", ["Employee"])
		_ensure_user(HR_MANAGER, "Hana", ["Employee", "HR Manager"])
		cls.employee = cls.seed["employee"]
		cls.original = frappe.db.get_value("Employee", cls.employee, CHAIN_FIELDS, as_dict=True)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for user in (ADMIN, LEAD, HR_MANAGER):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		self._levels(ADMIN, LEAD)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.db.set_value("Employee", self.employee, dict(self.original))

	def _clean(self):
		names = frappe.get_all("Leave Application", {"employee": self.employee}, pluck="name")
		for name in names:
			for doctype, field in (
				("Comment", "reference_name"),
				("Version", "docname"),
				("Leave Ledger Entry", "transaction_name"),
				("PWA Notification", "reference_document_name"),
				("DocShare", "share_name"),
			):
				frappe.db.delete(doctype, {field: name})
			frappe.db.delete("Leave Application", name)
		claims = frappe.get_all("Expense Claim", {"employee": self.employee}, pluck="name")
		for name in claims:
			for doctype in ("GL Entry", "Payment Ledger Entry"):
				frappe.db.delete(doctype, {"voucher_no": name})
		clean_claims([self.employee])

	def _levels(self, hr_admin=None, team_lead=None, reports_to="manager"):
		frappe.db.set_value(
			"Employee",
			self.employee,
			{
				"custom_hr_admin": hr_admin,
				"custom_team_lead": team_lead,
				"reports_to": self.seed["manager"] if reports_to == "manager" else reports_to,
			},
		)

	def _apply(self, offset=0):
		frappe.set_user(EMPLOYEE_USER)
		day = str(frappe.utils.add_days(self.monday, offset))
		name = leave.apply("Annual Leave", day, day, reason="Family visit")["name"]
		frappe.set_user("Administrator")
		return name

	def _row(self, name, doctype="Leave Application"):
		field = chain.approver_field(doctype)
		values = frappe.db.get_value(
			doctype,
			name,
			[field, "status", "docstatus", chain.LEVEL_FIELD, chain.TRAIL_FIELD],
			as_dict=True,
		)
		values.trail = json.loads(values.get(chain.TRAIL_FIELD) or "[]")
		return values

	def _act(self, user, name, decision="approve", reason="", kind="leave"):
		frappe.set_user(user)
		try:
			return approvals.act(kind, name, decision, reason=reason)
		finally:
			frappe.set_user("Administrator")

	# --- who decides

	def test_three_levels_in_order(self):
		self.assertEqual(chain.approvers_for(self.employee), [ADMIN, LEAD, MANAGER_USER])
		name = self._apply()
		row = self._row(name)
		self.assertEqual((row.leave_approver, row.custom_approval_level), (ADMIN, 1))

		self._act(ADMIN, name)
		row = self._row(name)
		self.assertEqual((row.leave_approver, row.custom_approval_level, row.status), (LEAD, 2, "Open"))
		# The new approver is told as HRMS tells a new approver.
		self.assertTrue(
			frappe.db.exists("PWA Notification", {"reference_document_name": name, "to_user": LEAD})
		)

		self._act(LEAD, name)
		row = self._row(name)
		self.assertEqual((row.leave_approver, row.custom_approval_level), (MANAGER_USER, 3))

		self._act(MANAGER_USER, name)
		row = self._row(name)
		self.assertEqual((row.status, row.docstatus), ("Approved", 1))
		self.assertEqual(
			[(t["level"], t["user"], t["decision"]) for t in row.trail],
			[(1, ADMIN, "Approve"), (2, LEAD, "Approve"), (3, MANAGER_USER, "Approve")],
		)

	def test_level_skipped_when_empty(self):
		self._levels(ADMIN, None)
		self.assertEqual(chain.approvers_for(self.employee), [ADMIN, MANAGER_USER])
		name = self._apply()
		self._act(ADMIN, name)
		row = self._row(name)
		self.assertEqual((row.leave_approver, row.custom_approval_level), (MANAGER_USER, 2))
		self._act(MANAGER_USER, name)
		self.assertEqual(self._row(name).status, "Approved")

	def test_applicant_never_own_approver(self):
		self._levels(EMPLOYEE_USER, LEAD)
		self.assertEqual(chain.approvers_for(self.employee), [LEAD, MANAGER_USER])
		name = self._apply()
		self.assertEqual(self._row(name).leave_approver, LEAD)
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaises(frappe.PermissionError):
			chain.decide(frappe.get_doc("Leave Application", name), "Approve", "")
		frappe.set_user("Administrator")

	def test_same_person_two_levels_once(self):
		self._levels(ADMIN, ADMIN)
		self.assertEqual(chain.approvers_for(self.employee), [ADMIN, MANAGER_USER])
		name = self._apply()
		self._act(ADMIN, name)
		self.assertEqual(self._row(name).leave_approver, MANAGER_USER)

	def test_reject_needs_reason(self):
		name = self._apply()
		with self.assertRaisesRegex(frappe.ValidationError, REASON_REQUIRED):
			self._act(ADMIN, name, "reject", "  ")
		frappe.set_user(ADMIN)
		with self.assertRaisesRegex(frappe.ValidationError, REASON_REQUIRED):
			chain.decide(frappe.get_doc("Leave Application", name), "Reject", "")
		frappe.set_user("Administrator")
		row = self._row(name)
		self.assertEqual((row.status, row.custom_approval_level), ("Open", 1))

	def test_reject_at_level_two_stops_chain(self):
		name = self._apply()
		self._act(ADMIN, name)
		self._act(LEAD, name, "reject", "Exam week")
		row = self._row(name)
		self.assertEqual((row.status, row.docstatus, row.leave_approver), ("Rejected", 1, LEAD))
		self.assertEqual([t["decision"] for t in row.trail], ["Approve", "Reject"])
		with self.assertRaises(frappe.PermissionError):
			self._act(MANAGER_USER, name)

	def test_queue_shows_only_current_level(self):
		name = self._apply()
		frappe.set_user(LEAD)
		self.assertEqual(approvals.queue("leave"), [])
		frappe.set_user(ADMIN)
		self.assertEqual([r["name"] for r in approvals.queue("leave")], [name])
		frappe.set_user("Administrator")
		self._act(ADMIN, name)
		frappe.set_user(ADMIN)
		self.assertEqual(approvals.queue("leave"), [])
		frappe.set_user(LEAD)
		self.assertEqual([r["name"] for r in approvals.queue("leave")], [name])
		frappe.set_user("Administrator")

	def test_expense_claim_after_chain_waits_for_payment(self):
		frappe.set_user(EMPLOYEE_USER)
		name = expense._create(self.employee, [item()], "Client visit", "", [fixture("receipt.png")])["name"]
		frappe.set_user("Administrator")
		self.assertEqual(self._row(name, "Expense Claim").expense_approver, ADMIN)
		for user in (ADMIN, LEAD, MANAGER_USER):
			self._act(user, name, kind="expense")
		row = frappe.db.get_value(
			"Expense Claim", name, ["approval_status", "status", "docstatus"], as_dict=True
		)
		self.assertEqual((row.approval_status, row.status, row.docstatus), ("Approved", "Unpaid", 1))

	# --- fallback and the desk

	def test_no_chain_data_keeps_ported_routing(self):
		self._levels(None, None)
		self.assertEqual(chain.approvers_for(self.employee), [])
		name = self._apply()
		row = self._row(name)
		self.assertEqual((row.leave_approver, row.custom_approval_level), (MANAGER_USER, 0))
		self._act(MANAGER_USER, name)
		self.assertEqual(self._row(name).status, "Approved")

	def test_desk_approve_below_last_level_refused(self):
		name = self._apply()
		frappe.set_user(ADMIN)
		doc = frappe.get_doc("Leave Application", name)
		doc.status = "Approved"
		doc.flags.ignore_permissions = True
		with self.assertRaisesRegex(
			frappe.ValidationError,
			r"This request needs approval at level 1 of 3 \(HR Admin\) before it can be approved\.",
		):
			doc.save()
		frappe.set_user("Administrator")

	def test_desk_route_change_refused(self):
		name = self._apply()
		frappe.set_user(HR_MANAGER)
		doc = frappe.get_doc("Leave Application", name)
		doc.leave_approver = MANAGER_USER
		with self.assertRaisesRegex(frappe.ValidationError, "set by the approval chain"):
			doc.save()
		frappe.set_user("Administrator")

	def test_hr_manager_acts_on_behalf_in_desk(self):
		name = self._apply()
		frappe.set_user(HR_MANAGER)
		state = chain.decide_from_desk("Leave Application", name, "Approve")
		frappe.set_user("Administrator")
		self.assertEqual((state["level"], state["levels"], state["approver"]), (2, 3, LEAD))
		trail = self._row(name).trail
		self.assertEqual(trail[0]["user"], HR_MANAGER)
		self.assertEqual(trail[0]["on_behalf_of"], ADMIN)

	def test_desk_reject_prompts_reason_and_others_cannot_act(self):
		name = self._apply()
		frappe.set_user(LEAD)
		with self.assertRaises(frappe.PermissionError):
			chain.decide_from_desk("Leave Application", name, "Approve")
		frappe.set_user(ADMIN)
		with self.assertRaisesRegex(frappe.ValidationError, REASON_REQUIRED):
			chain.decide_from_desk("Leave Application", name, "Reject")
		chain.decide_from_desk("Leave Application", name, "Reject", "Not this week")
		frappe.set_user("Administrator")
		self.assertEqual(self._row(name).status, "Rejected")

	def test_desk_state_onload(self):
		name = self._apply()
		frappe.set_user(ADMIN)
		doc = frappe.get_doc("Leave Application", name)
		doc.run_method("onload")
		state = doc.get_onload().get("connect_chain")
		frappe.set_user("Administrator")
		self.assertEqual(
			(state["level"], state["levels"], state["label"], state["can_act"]), (1, 3, "HR Admin", True)
		)

	def test_attendance_request_starts_chain(self):
		doc = frappe.get_doc(
			{
				"doctype": "Attendance Request",
				"employee": self.employee,
				"from_date": self.monday,
				"to_date": self.monday,
				"reason": "On Duty",
			}
		)
		chain.start(doc)
		self.assertEqual((doc.custom_current_approver, doc.custom_approval_level), (ADMIN, 1))

	def test_employee_cannot_set_own_chain(self):
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc("Employee", self.employee)
		doc.custom_team_lead = EMPLOYEE_USER
		doc.flags.ignore_permissions = True
		with self.assertRaisesRegex(frappe.ValidationError, "Only HR can change approvers"):
			doc.save()
		frappe.set_user("Administrator")
