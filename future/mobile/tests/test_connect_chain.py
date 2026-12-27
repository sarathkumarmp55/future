"""Edfuture's approval chain (Task 6): HR Admin -> Team Lead -> Reporting Manager.

fatma (seed employee, reports to salim) gets an HR Admin and a Team Lead; each test sets the levels
it needs. Requests go through the app's own create and approvals.act, the desk through
chain.decide_from_desk and plain saves."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.api.v1 import approvals, attendance, expense, leave
from future.mobile.connect import chain
from future.mobile.connect.context import clear_settings_cache
from future.mobile.connect.fields import ensure_connect_fields
from future.mobile.custom_fields import ensure_property_setters
from future.mobile.tests.seed import (
	COMPANY,
	EMPLOYEE_USER,
	MANAGER_USER,
	RestoreConnectSettings,
	drop_level_employees,
	level_employee,
	run,
)
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_attendance_requests import clean_requests
from future.mobile.tests.test_expense import fixture, item
from future.mobile.tests.test_expense_routing import clean_claims
from future.mobile.tests.test_leave import _free_week

ADMIN = "chain.admin@alnoor.test"
LEAD = "chain.lead@alnoor.test"
HR_MANAGER = "chain.hrm@alnoor.test"
CHAIN_FIELDS = (
	"custom_approval_level_1",
	"custom_approval_level_2",
	"custom_approval_level_3",
	"custom_approval_level_4",
	"reports_to",
	"leave_approver",
	"expense_approver",
)
FOURTH = "chain.fourth@alnoor.test"
REASON_REQUIRED = "Please give a reason for rejecting."
NOT_APPROVER = "You are not the approver for this request."


class TestConnectChain(RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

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
		_ensure_user(FOURTH, "Fawaz", ["Employee"])
		cls.employee = cls.seed["employee"]
		cls.original = frappe.db.get_value("Employee", cls.employee, CHAIN_FIELDS, as_dict=True)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		drop_level_employees((ADMIN, LEAD, HR_MANAGER, FOURTH))
		for user in (ADMIN, LEAD, HR_MANAGER, FOURTH):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		# the comp-off test's holiday would stop other modules' leave tests on that day
		frappe.db.delete("Holiday", {"description": "Test chain comp-off"})
		frappe.db.commit()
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
			# an approved leave marks On Leave attendance, which would block the next test's leave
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
				"custom_approval_level_1": level_employee(hr_admin),
				"custom_approval_level_2": level_employee(team_lead),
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
			[field, "docstatus", chain.LEVEL_FIELD, chain.TRAIL_FIELD]
			+ (["status"] if frappe.get_meta(doctype).has_field("status") else []),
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

	def test_same_person_kept_at_last_level(self):
		"""The Reporting Manager named as HR Admin too decides once, last (fix round 1, ruling 5)."""
		self._levels(MANAGER_USER, LEAD)
		self.assertEqual(chain.approvers_for(self.employee), [LEAD, MANAGER_USER])
		self.assertEqual(chain.levels(self.employee)[-1][1], "Approval Level 1 / Reporting Manager")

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
			r"This request needs approval at level 1 of 3 \(Approval Level 1\) before it can be approved\.",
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
			(state["level"], state["levels"], state["label"], state["can_act"]), (1, 3, "Approval Level 1", True)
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
		doc.custom_approval_level_2 = level_employee(EMPLOYEE_USER)
		doc.flags.ignore_permissions = True
		with self.assertRaisesRegex(frappe.ValidationError, "Only HR can change approvers"):
			doc.save()
		frappe.set_user("Administrator")

	# --- fix round 1: the chain's own fields, desk rejection, re-pointing, more doctypes

	def _save_as(self, user, name, doctype="Leave Application", submit=False, **values):
		frappe.set_user(user)
		try:
			doc = frappe.get_doc(doctype, name)
			doc.update(values)
			doc.flags.ignore_permissions = True
			doc.submit() if submit else doc.save()
		finally:
			frappe.set_user("Administrator")

	def test_approver_zeroing_level_cannot_skip_levels(self):
		name = self._apply()
		for submit in (False, True):
			with self.assertRaisesRegex(frappe.ValidationError, "set by the approval chain"):
				self._save_as(ADMIN, name, submit=submit, custom_approval_level=0, status="Approved")
		row = self._row(name)
		self.assertEqual((row.status, row.docstatus, row.custom_approval_level), ("Open", 0, 1))

	def test_applicant_cannot_leave_the_chain(self):
		name = self._apply()
		with self.assertRaisesRegex(frappe.ValidationError, "set by the approval chain"):
			self._save_as(EMPLOYEE_USER, name, custom_approval_level=0)
		self.assertEqual(self._row(name).custom_approval_level, 1)

	def test_forged_trail_refused(self):
		name = self._apply()
		forged = json.dumps([{"level": 1, "user": ADMIN, "decision": "Approve", "at": "2026-01-01"}])
		with self.assertRaisesRegex(frappe.ValidationError, "set by the approval chain"):
			self._save_as(EMPLOYEE_USER, name, custom_approval_trail=forged)

	def test_level_cannot_be_raised_on_a_request_outside_the_chain(self):
		self._levels(None, None)
		name = self._apply()
		with self.assertRaisesRegex(frappe.ValidationError, "set by the approval chain"):
			self._save_as(EMPLOYEE_USER, name, custom_approval_level=3)

	def test_desk_rejection_status_refused(self):
		name = self._apply()
		with self.assertRaisesRegex(frappe.ValidationError, "Use the Reject button"):
			self._save_as(ADMIN, name, status="Rejected")
		self.assertEqual(self._row(name).status, "Open")

	def test_desk_approve_allowed_at_last_level(self):
		name = self._apply()
		self._act(ADMIN, name)
		self._act(LEAD, name)
		self._save_as(MANAGER_USER, name, status="Approved")
		self._save_as(MANAGER_USER, name, submit=True)
		row = self._row(name)
		self.assertEqual((row.status, row.docstatus), ("Approved", 1))
		self.assertEqual(row.trail[-1]["user"], MANAGER_USER)

	def test_desk_decide_refuses_stale_form(self):
		name = self._apply()
		stale = str(frappe.db.get_value("Leave Application", name, "modified"))
		frappe.db.set_value("Leave Application", name, "description", "changed", update_modified=True)
		frappe.set_user(ADMIN)
		with self.assertRaisesRegex(frappe.ValidationError, "This request has changed"):
			chain.decide_from_desk("Leave Application", name, "Approve", expected_modified=stale)
		frappe.set_user("Administrator")

	def test_open_requests_follow_a_level_change(self):
		name = self._apply()
		self._act(ADMIN, name)  # now at level 2, the Team Lead
		new_lead = HR_MANAGER
		employee = frappe.get_doc("Employee", self.employee)
		employee.custom_approval_level_2 = level_employee(new_lead)
		employee.save(ignore_permissions=True)
		row = self._row(name)
		self.assertEqual((row.leave_approver, row.custom_approval_level), (new_lead, 2))
		self.assertTrue(
			frappe.db.exists("PWA Notification", {"reference_document_name": name, "to_user": new_lead})
		)
		# Team Lead removed: level 2 is now the Reporting Manager (the nearest remaining level).
		employee.reload()
		employee.custom_approval_level_2 = None
		employee.save(ignore_permissions=True)
		row = self._row(name)
		self.assertEqual((row.leave_approver, row.custom_approval_level), (MANAGER_USER, 2))
		# No chain left: the ported routing (Employee.leave_approver, level 0).
		employee.reload()
		employee.custom_approval_level_1 = None
		employee.save(ignore_permissions=True)
		row = self._row(name)
		self.assertEqual((row.leave_approver, row.custom_approval_level), (MANAGER_USER, 0))

	def test_expense_level_move_notifies_next_approver(self):
		frappe.set_user(EMPLOYEE_USER)
		name = expense._create(self.employee, [item()], "Client visit", "", [fixture("receipt.png")])["name"]
		frappe.set_user("Administrator")
		self._act(ADMIN, name, kind="expense")
		self.assertEqual(self._row(name, "Expense Claim").expense_approver, LEAD)
		self.assertTrue(
			frappe.db.exists(
				"PWA Notification",
				{"reference_document_type": "Expense Claim", "reference_document_name": name, "to_user": LEAD},
			)
		)

	# --- Attendance Request

	def _attendance(self):
		frappe.set_user(EMPLOYEE_USER)
		name = attendance.request_create(str(self.monday), str(self.monday), "Official Meeting / Client Visit")[
			"name"
		]
		frappe.set_user("Administrator")
		return name

	def test_attendance_request_full_chain(self):
		name = self._attendance()
		row = self._row(name, "Attendance Request")
		self.assertEqual((row.custom_current_approver, row.custom_approval_level), (ADMIN, 1))
		self.assertTrue(
			frappe.db.exists("PWA Notification", {"reference_document_name": name, "to_user": ADMIN})
		)
		frappe.set_user(LEAD)
		self.assertEqual(approvals.queue("attendance"), [])
		frappe.set_user("Administrator")
		for user, level in ((ADMIN, 2), (LEAD, 3)):
			self._act(user, name, kind="attendance")
			self.assertEqual(self._row(name, "Attendance Request").custom_approval_level, level)
		self.assertTrue(
			frappe.db.exists("PWA Notification", {"reference_document_name": name, "to_user": MANAGER_USER})
		)
		self._act(MANAGER_USER, name, kind="attendance")
		row = self._row(name, "Attendance Request")
		self.assertEqual(row.docstatus, 1)
		self.assertEqual([t["level"] for t in row.trail], [1, 2, 3])

	def test_attendance_request_reject_with_reason(self):
		name = self._attendance()
		with self.assertRaisesRegex(frappe.ValidationError, REASON_REQUIRED):
			self._act(ADMIN, name, "reject", "", kind="attendance")
		self._act(ADMIN, name, "reject", "Was in office", kind="attendance")
		values = frappe.db.get_value(
			"Attendance Request", name, ["docstatus", "hr_api_rejected"], as_dict=True
		)
		self.assertEqual((values.docstatus, values.hr_api_rejected), (0, 1))
		# The ported guard (only HR) answers the applicant; the chain refuses HR too.
		with self.assertRaises(frappe.ValidationError):
			self._save_as(EMPLOYEE_USER, name, "Attendance Request", hr_api_rejected=0)
		with self.assertRaisesRegex(frappe.ValidationError, "set by the approval chain"):
			self._save_as(HR_MANAGER, name, "Attendance Request", hr_api_rejected=0)

	# --- Compensatory Leave Request

	def _comp_off_setup(self):
		comp = "Test Chain Comp Off"
		if not frappe.db.exists("Leave Type", comp):
			frappe.get_doc(
				{"doctype": "Leave Type", "leave_type_name": comp, "is_carry_forward": 1, "is_compensatory": 1}
			).insert(ignore_permissions=True)
		frappe.db.set_single_value(
			"Future Connect Settings", {"comp_off_leave_type": comp, "comp_off_valid_days": 60}
		)
		clear_settings_cache()
		holiday_list = frappe.db.get_value("Company", COMPANY, "default_holiday_list")
		hl = frappe.get_doc("Holiday List", holiday_list)
		worked = "2026-12-06"
		if worked not in {str(h.holiday_date) for h in hl.holidays}:
			hl.append("holidays", {"holiday_date": worked, "description": "Test chain comp-off"})
			hl.save(ignore_permissions=True)
		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"custom_payroll_group": "Staff",
				"first_name": "Chain",
				"last_name": "CompOff",
				"gender": "Female",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"company": COMPANY,
				"status": "Active",
				"holiday_list": holiday_list,
				"custom_approval_level_1": level_employee(ADMIN),
				"custom_approval_level_2": level_employee(LEAD),
				"reports_to": self.seed["manager"],
			}
		).insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": employee.name,
				"attendance_date": worked,
				"status": "Present",
				"company": COMPANY,
			}
		).submit()
		request = frappe.get_doc(
			{
				"doctype": "Compensatory Leave Request",
				"employee": employee.name,
				"leave_type": comp,
				"work_from_date": worked,
				"work_end_date": worked,
				"reason": "Worked on a holiday",
			}
		).insert(ignore_permissions=True)
		return request.name

	def _desk(self, user, name, decision="Approve", reason=""):
		frappe.set_user(user)
		try:
			return chain.decide_from_desk("Compensatory Leave Request", name, decision, reason)
		finally:
			frappe.set_user("Administrator")

	def test_comp_off_full_chain_grants_allocation(self):
		name = self._comp_off_setup()
		row = self._row(name, "Compensatory Leave Request")
		self.assertEqual((row.custom_current_approver, row.custom_approval_level), (ADMIN, 1))
		with self.assertRaisesRegex(frappe.ValidationError, r"level 1 of 3 \(Approval Level 1\)"):
			self._save_as(ADMIN, name, "Compensatory Leave Request", submit=True)
		self._desk(ADMIN, name)
		self._desk(LEAD, name)
		with patch("hrms.hr.utils.nowdate", return_value="2026-12-31"):
			self._desk(MANAGER_USER, name)
		values = frappe.db.get_value(
			"Compensatory Leave Request", name, ["docstatus", "leave_allocation"], as_dict=True
		)
		self.assertEqual(values.docstatus, 1)
		self.assertTrue(values.leave_allocation)

	def test_comp_off_reject_is_final(self):
		name = self._comp_off_setup()
		self._desk(ADMIN, name)
		self._desk(LEAD, name, "Reject", "Not a holiday duty")
		values = frappe.db.get_value(
			"Compensatory Leave Request", name, ["docstatus", "custom_rejected"], as_dict=True
		)
		self.assertEqual((values.docstatus, values.custom_rejected), (0, 1))
		with self.assertRaisesRegex(frappe.ValidationError, "set by the approval chain"):
			self._save_as(ADMIN, name, "Compensatory Leave Request", custom_rejected=0)
		with self.assertRaises(frappe.ValidationError):
			self._save_as(MANAGER_USER, name, "Compensatory Leave Request", submit=True)

	# --- fix round 2: re-pointing by who has decided

	def _employee_set(self, **values):
		employee = frappe.get_doc("Employee", self.employee)
		employee.update(values)
		employee.save(ignore_permissions=True)

	def _state(self, name):
		row = self._row(name)
		return (row.leave_approver, row.custom_approval_level, len(chain.levels(self.employee)))

	def test_repoint_removing_an_earlier_level_keeps_the_team_lead(self):
		name = self._apply()
		self._act(ADMIN, name)  # waiting at the Team Lead, level 2 of 3
		self._employee_set(custom_approval_level_1=None)
		self.assertEqual(self._state(name), (LEAD, 1, 2))

	def test_repoint_adding_an_earlier_level_does_not_ask_it(self):
		self._levels(None, LEAD)
		name = self._apply()  # waiting at the Team Lead, level 1 of 2
		self._employee_set(custom_approval_level_1=level_employee(ADMIN))
		self.assertEqual(self._state(name), (LEAD, 2, 3))
		self.assertFalse(
			frappe.db.exists("PWA Notification", {"reference_document_name": name, "to_user": ADMIN})
		)

	def test_repoint_current_approver_removed_goes_to_next_undecided(self):
		name = self._apply()
		self._act(ADMIN, name)  # ADMIN approved; waiting at the Team Lead
		self._employee_set(custom_approval_level_2=None)
		self.assertEqual(self._state(name), (MANAGER_USER, 2, 2))
		self.assertTrue(
			frappe.db.exists("PWA Notification", {"reference_document_name": name, "to_user": MANAGER_USER})
		)

	def test_repoint_all_approved_waits_for_last_never_approves(self):
		name = self._apply()
		self._act(ADMIN, name)  # ADMIN approved; waiting at the Team Lead
		self._employee_set(custom_approval_level_2=None, reports_to=None)  # chain: [ADMIN], who approved
		self.assertEqual(self._state(name), (ADMIN, 1, 1))
		row = self._row(name)
		self.assertEqual((row.status, row.docstatus), ("Open", 0))

	# --- Approval Levels 1-4 (Employees) and the settings (HOD and leave matrix, 2026-12-27)

	def _settings(self, **values):
		previous = {k: frappe.db.get_single_value("Future Connect Settings", k) for k in values}
		frappe.db.set_single_value("Future Connect Settings", values)
		clear_settings_cache()
		self.addCleanup(self._restore_settings, previous)

	def _restore_settings(self, previous):
		frappe.db.set_single_value("Future Connect Settings", previous)
		clear_settings_cache()

	def test_four_levels_then_reporting_manager(self):
		frappe.db.set_value(
			"Employee",
			self.employee,
			{
				"custom_approval_level_3": level_employee(HR_MANAGER),
				"custom_approval_level_4": level_employee(FOURTH),
			},
		)
		self._settings(chain_level_2_label="Zonal Academic Coordinator")
		self.assertEqual(
			chain.levels(self.employee),
			[
				(ADMIN, "Approval Level 1"),
				(LEAD, "Zonal Academic Coordinator"),
				(HR_MANAGER, "Approval Level 3"),
				(FOURTH, "Approval Level 4"),
				(MANAGER_USER, "Reporting Manager"),
			],
		)
		name = self._apply()
		for level, user in enumerate((ADMIN, LEAD, HR_MANAGER, FOURTH), start=1):
			row = self._row(name)
			self.assertEqual((row.leave_approver, row.custom_approval_level), (user, level))
			self._act(user, name)
		self.assertEqual(self._row(name).leave_approver, MANAGER_USER)
		self._act(MANAGER_USER, name)
		self.assertEqual(self._row(name).status, "Approved")

	def test_level_without_login_is_skipped(self):
		"""A level whose employee has no login yet (13 approvers on erp.edfuture.in) is passed over."""
		no_login = frappe.get_doc(
			{
				"doctype": "Employee",
				"custom_payroll_group": "Staff",
				"first_name": "No Login",
				"gender": "Male",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"company": COMPANY,
				"status": "Active",
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Employee", self.employee, "custom_approval_level_1", no_login.name)
		self.assertEqual(chain.approvers_for(self.employee), [LEAD, MANAGER_USER])

	def test_reporting_manager_only_setting(self):
		self._levels(None, None)
		self.assertEqual(chain.approvers_for(self.employee), [])
		self._settings(chain_reporting_manager_only=1)
		self.assertEqual(chain.levels(self.employee), [(MANAGER_USER, "Reporting Manager")])
		self.assertTrue(chain.is_chain_approver(MANAGER_USER))
		name = self._apply()
		row = self._row(name)
		self.assertEqual((row.leave_approver, row.custom_approval_level), (MANAGER_USER, 1))
		self._act(MANAGER_USER, name)
		self.assertEqual(self._row(name).status, "Approved")

	def test_final_decision_informs_role(self):
		self._settings(chain_inform_role="HR Manager")
		name = self._apply()
		for user in (ADMIN, LEAD):
			self._act(user, name)
		self.assertFalse(
			frappe.db.exists("Notification Log", {"document_name": name, "for_user": HR_MANAGER})
		)
		self._act(MANAGER_USER, name)
		log = frappe.db.get_value(
			"Notification Log", {"document_name": name, "for_user": HR_MANAGER}, ["subject", "type"], as_dict=True
		)
		self.assertTrue(log)
		self.assertIn("approved", log.subject)
		self.assertFalse(
			frappe.db.exists("Notification Log", {"document_name": name, "for_user": EMPLOYEE_USER})
		)

	def test_no_inform_role_informs_nobody(self):
		self._settings(chain_inform_role="")
		name = self._apply()
		for user in (ADMIN, LEAD):
			self._act(user, name)
		self._act(MANAGER_USER, name, "reject", "Exams week")
		self.assertFalse(frappe.db.exists("Notification Log", {"document_name": name, "for_user": HR_MANAGER}))
