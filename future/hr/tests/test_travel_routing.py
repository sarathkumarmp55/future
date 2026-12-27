"""Travel approval routing (future.hr.travel.routing, connect.chain's stored level list, TR-16..TR-20,
TR-26): a travel claim is approved by the matrix's levels for its lines' natures instead of the
employee's chain; the list is stored on the claim, follows its lines until the first decision and
only grows after it; the final approval approves the policy exceptions when its approver may; with
the switch off (or on a claim without travel lines) routing is today's.

The seed gives fatma (employee, reports to salim, department Operations) and huda (HR User, here
Operations' HOD: the Department Head). Every test runs inside a savepoint that is rolled back (as
test_travel_claim)."""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from future.hr.tests import test_travel_claim as base
from future.hr.tests.test_travel_claim import HOTEL, HR_HEAD, hotel, own_vehicle
from future.hr.travel import claim, routing
from future.hr.travel.policy import SETTINGS, TOP
from future.mobile.api.v1 import approvals, attendance, leave
from future.mobile.connect import chain, progress
from future.mobile.tests.seed import (
	EMPLOYEE_USER,
	HR_USER,
	MANAGER_USER,
	level_employee,
)
from future.mobile.tests.test_leave import _free_week

MGMT = "travel.mgmt@alnoor.test"
FINANCE = "travel.finance@alnoor.test"
ADMIN = "route.admin@alnoor.test"
LEAD = "route.lead@alnoor.test"
FOOD = "Food"


def _user(email, name, roles=("Employee",)):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": name,
				"send_welcome_email": 0,
				"roles": [{"role": r} for r in roles],
			}
		).insert(ignore_permissions=True)


class TestTravelRouting(IntegrationTestCase):
	# test_travel_claim's fixtures (imported as a module: its tests do not run twice)
	desk_claim = base.TestTravelClaim.desk_claim
	app_claim = base.TestTravelClaim.app_claim
	save_as = base.TestTravelClaim.save_as
	switch = base.TestTravelClaim.switch

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = base.run()
		frappe.db.commit()
		cls.employee = cls.seed["employee"]

	def setUp(self):
		base.TestTravelClaim.setUp(self)
		# A final approver submits the claim with their own permissions: HRMS lets only a role with
		# write on Expense Claim (Expense Approver) submit another employee's claim
		# (ExpenseClaim.validate_employee_scope).
		_user(MGMT, "Mona", ("Employee", "Expense Approver"))
		for email, name in ((FINANCE, "Faisal"), (ADMIN, "Aisha"), (LEAD, "Lateef")):
			_user(email, name)
		frappe.db.set_single_value(SETTINGS, {"travel_management_user": MGMT, "travel_finance_head": FINANCE})
		self.department = frappe.db.get_value("Employee", self.employee, "department")
		frappe.db.set_value("Department", self.department, {"custom_hod": self.seed["hr_employee"]})
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def tearDown(self):
		base.TestTravelClaim.tearDown(self)
		for user in (MGMT, FINANCE, ADMIN, LEAD):
			frappe.clear_cache(user=user)

	# -- helpers -----------------------------------------------------------------------------------

	def act(self, user, name, decision="approve", reason=""):
		frappe.set_user(user)
		try:
			return approvals.act("expense", name, decision, reason=reason)
		finally:
			frappe.set_user("Administrator")

	def row(self, name):
		values = frappe.db.get_value(
			"Expense Claim",
			name,
			[
				"expense_approver",
				chain.LEVEL_FIELD,
				chain.LEVELS_FIELD,
				chain.TRAIL_FIELD,
				"approval_status",
				"docstatus",
			],
			as_dict=True,
		)
		values.levels = [tuple(x) for x in json.loads(values.get(chain.LEVELS_FIELD) or "[]")]
		return values

	def queue(self, user, kind="expense"):
		frappe.set_user(user)
		try:
			return [r["name"] for r in approvals.queue(kind)]
		finally:
			frappe.set_user("Administrator")

	def chain_data(self, on=True):
		frappe.db.set_value(
			"Employee",
			self.employee,
			{
				"custom_approval_level_1": level_employee(ADMIN if on else None),
				"custom_approval_level_2": level_employee(LEAD if on else None),
			},
		)

	# -- Review Focus 2 ----------------------------------------------------------------------------

	def test_mixed_claim_levels_and_sanction(self):
		"""A non-travel line, an own-vehicle line within the limits and an over-limit hotel: only the
		hotel needs the exception; levels RM/DH (the Department Head, who meets both), HR Head,
		Management; the final approval approves the hotel's exception (TR-19), the other lines keep
		their sanction."""
		frappe.db.set_value("Employee", self.employee, "grade", TOP)  # Top: no odometer photos needed
		doc = self.desk_claim(
			{"expense_type": FOOD, "amount": 40},
			own_vehicle(km=40, amount=280),
			hotel(amount=9000, custom_exception_reason="Conference hotel"),
		)
		food, vehicle, stay = doc.expenses
		self.assertFalse(food.custom_travel_item)
		self.assertEqual((vehicle.custom_needs_exception, vehicle.sanctioned_amount), (0, 280))
		self.assertEqual(
			(stay.custom_needs_exception, stay.custom_policy_amount, stay.sanctioned_amount), (1, 8000, 8000)
		)
		# the hotel above its limit is an Upgrade too: its "HR Head / Management" is met by the exception's
		self.assertEqual(
			routing.natures(doc), ["Local Conveyance", "Inland Travel", "Policy Exception", "Upgrade"]
		)

		row = self.row(doc.name)
		self.assertEqual(
			row.levels, [(HR_USER, "Department Head"), (HR_HEAD, "HR Head"), (MGMT, "Management")]
		)
		self.assertEqual((row.expense_approver, row.custom_approval_level), (HR_USER, 1))
		self.assertNotIn(doc.name, self.queue(MANAGER_USER))  # the employee's own approver is not asked

		self.act(HR_USER, doc.name)
		row = self.row(doc.name)
		self.assertEqual((row.expense_approver, row.custom_approval_level), (HR_HEAD, 2))
		self.assertEqual(
			frappe.db.get_value("Expense Claim Detail", stay.name, "sanctioned_amount"), 8000
		)  # an approval below the last level approves no exception

		self.act(HR_HEAD, doc.name)
		row = self.row(doc.name)
		self.assertEqual((row.expense_approver, row.custom_approval_level), (MGMT, 3))
		# TR-20: Management (named on no Employee) sees the Approvals segment and the claim, and may read it.
		self.assertTrue(chain.is_chain_approver(MGMT))
		self.assertEqual(self.queue(MGMT), [doc.name])
		self.assertTrue(frappe.has_permission("Expense Claim", "read", doc=doc.name, user=MGMT))

		self.act(MGMT, doc.name)
		doc.reload()
		self.assertEqual((doc.docstatus, doc.approval_status), (1, "Approved"))
		self.assertEqual([r.sanctioned_amount for r in doc.expenses], [40, 280, 9000])
		self.assertEqual([r.custom_exception_approved for r in doc.expenses], [0, 0, 1])
		self.assertEqual(doc.total_sanctioned_amount, 9320)
		self.assertEqual(
			[(t["level"], t["user"]) for t in json.loads(doc.custom_approval_trail)],
			[(1, HR_USER), (2, HR_HEAD), (3, MGMT)],
		)

	# -- Review Focus 5 ----------------------------------------------------------------------------

	def test_switch_off_chain_identical(self):
		"""Switch off: a travel-type claim, a leave, an attendance request and a comp-off request route as
		the employee's chain says, nothing stored; switch on: the same for a claim without travel lines
		and the other chains. Every level's queue the same, off and on."""
		self.chain_data()
		expected = [
			(ADMIN, "Approval Level 1"),
			(LEAD, "Approval Level 2"),
			(MANAGER_USER, "Reporting Manager"),
		]
		self.assertEqual(chain.levels(self.employee), expected)

		def check(doc, field):
			self.assertFalse(doc.get(chain.LEVELS_FIELD))
			self.assertEqual(chain.doc_levels(doc), expected)
			self.assertEqual((doc.get(field), doc.get(chain.LEVEL_FIELD)), (ADMIN, 1))

		def others():
			for doctype, values in (
				(
					"Leave Application",
					{"leave_type": "Annual Leave", "from_date": nowdate(), "to_date": nowdate()},
				),
				("Attendance Request", {"from_date": nowdate(), "to_date": nowdate(), "reason": "On Duty"}),
				("Compensatory Leave Request", {"work_from_date": nowdate(), "work_end_date": nowdate()}),
			):
				doc = frappe.get_doc({"doctype": doctype, "employee": self.employee, **values})
				chain.start(doc)
				check(doc, chain.approver_field(doctype))

		# a real leave and attendance request waiting at level 1 (the HR Admin)
		monday = _free_week(self.seed)
		frappe.set_user(EMPLOYEE_USER)
		leave_name = leave.apply("Annual Leave", str(monday), str(monday), reason="Family visit")["name"]
		visit = "Official Meeting / Client Visit"
		attendance_name = attendance.request_create(str(monday), str(monday), visit)["name"]
		frappe.set_user("Administrator")
		other_kinds = ("leave", "attendance", "compoff")

		def other_queues():
			return {(u, k): self.queue(u, k) for u in (ADMIN, LEAD, MANAGER_USER) for k in other_kinds}

		self.switch(False)
		queues_off = other_queues()
		self.assertEqual(queues_off[(ADMIN, "leave")], [leave_name])
		self.assertEqual(queues_off[(ADMIN, "attendance")], [attendance_name])
		self.assertEqual(queues_off[(LEAD, "leave")], [])
		off = self.desk_claim(hotel(amount=3000))
		check(off, "expense_approver")
		self.assertFalse(off.expenses[0].custom_travel_item)
		others()
		self.assertEqual(self.queue(ADMIN), [off.name])
		self.assertEqual(self.queue(LEAD), [])
		off.remark = "Edited"  # a later save while off: still the employee's chain
		self.save_as(off, EMPLOYEE_USER)
		check(self.row_doc(off.name), "expense_approver")

		self.switch(True)
		plain = self.desk_claim({"expense_type": FOOD, "amount": 40})
		check(plain, "expense_approver")
		others()
		self.assertEqual(self.queue(ADMIN), [plain.name, off.name])
		self.assertEqual(self.queue(LEAD), [])
		self.assertEqual(other_queues(), queues_off)
		# a later save of a claim without travel lines: still the employee's chain
		plain.remark = "Edited"
		self.save_as(plain, EMPLOYEE_USER)
		check(self.row_doc(plain.name), "expense_approver")
		# the ported routing (no chain data) is untouched too
		self.chain_data(False)
		ported = self.desk_claim({"expense_type": FOOD, "amount": 40})
		self.assertEqual((ported.expense_approver, ported.custom_approval_level), (MANAGER_USER, 0))
		self.assertFalse(ported.get(chain.LEVELS_FIELD))

	def row_doc(self, name):
		return frappe.get_doc("Expense Claim", name)

	# -- the stored list ---------------------------------------------------------------------------

	def test_travel_matrix_replaces_employee_chain(self):
		"""An employee with chain data: a travel claim still goes by the matrix (Builder check 2)."""
		self.chain_data()
		doc = self.desk_claim(hotel(amount=3000))
		row = self.row(doc.name)
		self.assertEqual(row.levels, [(HR_USER, "Department Head"), (HR_HEAD, "HR Head")])
		self.assertEqual((row.expense_approver, row.custom_approval_level), (HR_USER, 1))
		self.assertEqual(self.queue(ADMIN), [])
		state = chain.desk_state(self.row_doc(doc.name))
		self.assertEqual((state["level"], state["levels"], state["label"]), (1, 2, "Department Head"))
		frappe.set_user(EMPLOYEE_USER)
		steps = progress.steps(self.row_doc(doc.name), "Expense Claim")
		frappe.set_user("Administrator")
		self.assertEqual([s["label"] for s in steps], ["Department Head", "HR Head"])

	def test_local_conveyance_only_reporting_manager(self):
		frappe.db.set_value("Employee", self.employee, "grade", TOP)
		doc = self.desk_claim(own_vehicle(km=40, amount=280))
		self.assertEqual(self.row(doc.name).levels, [(MANAGER_USER, "Reporting Manager")])
		# "Reporting Manager / Department Head": the RM, else the Department Head
		frappe.db.set_value("Employee", self.employee, "reports_to", None)
		doc = self.desk_claim(own_vehicle(km=40, amount=280))
		self.assertEqual(self.row(doc.name).levels, [(HR_USER, "Department Head")])

	def test_applicant_dropped_and_missing_level_noted(self):
		"""The Department Head's own claim skips them; nobody set as Management: skipped, with a note
		for HR."""
		frappe.db.set_value("Department", self.department, "custom_hod", self.employee)
		frappe.db.set_single_value(SETTINGS, "travel_management_user", None)
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		doc = self.desk_claim(hotel(custom_exception_reason="Client site"))
		self.assertEqual(self.row(doc.name).levels, [(HR_HEAD, "HR Head")])
		notes = frappe.get_all(
			"Comment",
			filters={
				"reference_doctype": "Expense Claim",
				"reference_name": doc.name,
				"comment_type": "Info",
			},
			pluck="content",
		)
		self.assertEqual(len([n for n in notes if "nobody is set as Management" in n]), 1)
		self.assertFalse([n for n in notes if "Department Head" in n])  # the applicant is not "nobody"
		self.save_as(doc, EMPLOYEE_USER)
		notes = frappe.get_all(
			"Comment",
			filters={
				"reference_doctype": "Expense Claim",
				"reference_name": doc.name,
				"comment_type": "Info",
			},
			pluck="content",
		)
		self.assertEqual(len([n for n in notes if "nobody is set as Management" in n]), 1)  # once

	def test_levels_follow_lines_until_first_decision(self):
		"""TR-17: recomputed on every save before a decision (a re-route moves the share and tells the new
		approver); after it, levels are only added, the claim stays where it is."""
		doc = self.desk_claim({"expense_type": FOOD, "amount": 40})
		self.assertEqual((doc.expense_approver, doc.custom_approval_level), (MANAGER_USER, 0))
		doc.append(
			"expenses", {"expense_date": nowdate(), "cost_center": doc.cost_center, **hotel(amount=3000)}
		)
		self.save_as(doc, EMPLOYEE_USER)
		row = self.row(doc.name)
		self.assertEqual(row.levels, [(HR_USER, "Department Head"), (HR_HEAD, "HR Head")])
		self.assertEqual((row.expense_approver, row.custom_approval_level), (HR_USER, 1))
		self.assertFalse(frappe.db.exists("DocShare", {"share_name": doc.name, "user": MANAGER_USER}))
		self.assertTrue(
			frappe.db.exists("PWA Notification", {"reference_document_name": doc.name, "to_user": HR_USER})
		)
		# a client-sent list never counts
		doc.reload()
		doc.set(chain.LEVELS_FIELD, json.dumps([[EMPLOYEE_USER, "Mine"]]))
		self.save_as(doc, EMPLOYEE_USER)
		self.assertEqual(self.row(doc.name).levels, [(HR_USER, "Department Head"), (HR_HEAD, "HR Head")])

		self.act(HR_USER, doc.name)
		doc.reload()
		doc.expenses[1].amount = 5000
		doc.expenses[1].custom_exception_reason = "Only hotel left"
		self.save_as(doc, EMPLOYEE_USER)
		row = self.row(doc.name)
		self.assertEqual(
			row.levels, [(HR_USER, "Department Head"), (HR_HEAD, "HR Head"), (MGMT, "Management")]
		)
		self.assertEqual((row.expense_approver, row.custom_approval_level), (HR_HEAD, 2))
		# the hotel line removed again: nothing is taken off after a decision
		doc.reload()
		doc.remove(doc.expenses[1])
		self.save_as(doc, EMPLOYEE_USER)
		self.assertEqual(len(self.row(doc.name).levels), 3)

	def test_back_to_employee_chain_when_no_travel_line_left(self):
		self.chain_data()
		doc = self.desk_claim(hotel(amount=3000))
		self.assertEqual(self.row(doc.name).expense_approver, HR_USER)
		doc.expenses[0].expense_type = FOOD
		self.save_as(doc, EMPLOYEE_USER)
		row = self.row(doc.name)
		self.assertEqual((row.levels, row.expense_approver, row.custom_approval_level), ([], ADMIN, 1))

	def test_stored_list_honoured_after_switch_off(self):
		"""An open claim keeps its stored list when the switch goes off (TR-17); a new one does not get
		one."""
		doc = self.desk_claim(hotel(amount=3000))
		self.switch(False)
		self.save_as(self.row_doc(doc.name), EMPLOYEE_USER)
		self.assertEqual(self.row(doc.name).levels, [(HR_USER, "Department Head"), (HR_HEAD, "HR Head")])
		self.act(HR_USER, doc.name)
		self.assertEqual(self.row(doc.name).expense_approver, HR_HEAD)
		self.act(HR_HEAD, doc.name)
		self.assertEqual(self.row(doc.name).approval_status, "Approved")

	def test_repoint_never_overwrites_stored_list(self):
		self.chain_data()
		doc = self.desk_claim(hotel(amount=3000))
		employee = frappe.get_doc("Employee", self.employee)
		employee.custom_approval_level_2 = None
		employee.reports_to = None
		employee.save(ignore_permissions=True)
		row = self.row(doc.name)
		self.assertEqual(row.levels, [(HR_USER, "Department Head"), (HR_HEAD, "HR Head")])
		self.assertEqual((row.expense_approver, row.custom_approval_level), (HR_USER, 1))

	def test_only_the_current_level_decides(self):
		doc = self.desk_claim(hotel(amount=3000))
		with self.assertRaises(frappe.PermissionError):
			self.act(HR_HEAD, doc.name)
		with self.assertRaises(frappe.PermissionError):
			self.act(MANAGER_USER, doc.name)
		self.assertEqual(self.queue(HR_HEAD), [])
		self.assertEqual(self.queue(HR_USER), [doc.name])
		self.assertFalse(chain.is_chain_approver(FINANCE))

	# -- TR-19: the final approval approves the exceptions -----------------------------------------

	def notes(self, name):
		return frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Expense Claim", "reference_name": name, "comment_type": "Comment"},
			pluck="content",
		)

	def test_final_approve_by_rm_without_exception_level_keeps_policy_sanction(self):
		"""TR-26: HR Head and Management resolve to nobody, so the list is the Department Head alone. Their
		final approval approves the claim but not the exception (they are no exception approver): the
		hotel stays at the policy amount, and HR is told."""
		frappe.db.set_single_value(SETTINGS, {"travel_hr_head": None, "travel_management_user": None})
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		doc = self.desk_claim(
			hotel(custom_exception_reason="Client site"), {"expense_type": FOOD, "amount": 40}
		)
		self.assertEqual(self.row(doc.name).levels, [(HR_USER, "Department Head")])
		frappe.get_doc("User", HR_USER).remove_roles("HR Manager", "System Manager")  # plain HR User
		self.act(HR_USER, doc.name)
		doc.reload()
		self.assertEqual((doc.docstatus, doc.approval_status), (1, "Approved"))
		self.assertEqual([r.sanctioned_amount for r in doc.expenses], [3500, 40])
		self.assertFalse(doc.expenses[0].custom_exception_approved)
		self.assertEqual(self.notes(doc.name), [claim.FINAL_NOT_APPROVER_NOTE])

	def test_final_approval_by_applicant_leaves_exceptions(self):
		"""The final approver is one of the claim's applicants (here its owner): the claim is approved, its
		exceptions are not (TR-26: the applicant check stays), and HR is told."""
		doc = self.desk_claim(hotel(custom_exception_reason="Client site"))
		self.act(HR_USER, doc.name)
		self.act(HR_HEAD, doc.name)
		frappe.db.set_value("Expense Claim", doc.name, "owner", MGMT, update_modified=False)
		self.act(MGMT, doc.name)
		doc.reload()
		self.assertEqual((doc.approval_status, doc.expenses[0].sanctioned_amount), ("Approved", 3500))
		self.assertFalse(doc.expenses[0].custom_exception_approved)
		self.assertEqual(self.notes(doc.name), [claim.FINAL_APPLICANT_NOTE])

	def test_final_approval_needs_linked_login(self):
		frappe.db.set_value("Employee", self.employee, "grade", TOP)
		doc = self.desk_claim(hotel(amount=9000, custom_exception_reason="Conference hotel"))
		self.act(HR_USER, doc.name)
		self.act(HR_HEAD, doc.name)
		frappe.db.set_value("Employee", self.employee, "user_id", None)
		try:
			self.act(MGMT, doc.name)
		finally:
			frappe.db.set_value("Employee", self.employee, "user_id", EMPLOYEE_USER)
		doc.reload()
		self.assertEqual((doc.approval_status, doc.expenses[0].sanctioned_amount), ("Approved", 8000))
		self.assertFalse(doc.expenses[0].custom_exception_approved)
		self.assertEqual(self.notes(doc.name), [claim.FINAL_NO_LOGIN_NOTE])

	def test_final_flag_not_reachable_from_desk_save(self):
		"""The last level's approver approving by a plain Desk save would skip the exceptions: refused, the
		Approve button (decide) is the way. A client cannot tick the exception either."""
		frappe.db.set_value("Employee", self.employee, "grade", TOP)
		doc = self.desk_claim(hotel(amount=9000, custom_exception_reason="Conference hotel"))
		self.act(HR_USER, doc.name)
		self.act(HR_HEAD, doc.name)
		doc = self.row_doc(doc.name)
		doc.approval_status = "Approved"
		doc.flags.ignore_permissions = True
		with self.assertRaisesRegex(frappe.ValidationError, "Use the Approve button"):
			self.save_as(doc, MGMT)
		doc = self.row_doc(doc.name)
		doc.expenses[0].custom_exception_approved = 1
		doc.flags.ignore_permissions = True
		with self.assertRaisesRegex(frappe.ValidationError, "Only the HR Head"):
			self.save_as(doc, EMPLOYEE_USER)
		self.assertFalse(frappe.flags.get(claim.FINAL_APPROVAL_FLAG))

	def test_legacy_line_stays_for_hr_head(self):
		"""A line from an older app: Policy Exception level, sanctioned 0 even after the final approval."""
		item = {"expense_type": HOTEL, "expense_date": nowdate(), "amount": "5000"}
		doc = self.app_claim([item])
		self.assertEqual(routing.natures(doc), ["Inland Travel", "Policy Exception"])
		self.assertEqual(
			self.row(doc.name).levels,
			[(HR_USER, "Department Head"), (HR_HEAD, "HR Head"), (MGMT, "Management")],
		)
		for user in (HR_USER, HR_HEAD, MGMT):
			self.act(user, doc.name)
		doc.reload()
		self.assertEqual((doc.approval_status, doc.expenses[0].sanctioned_amount), ("Approved", 0))
		self.assertFalse(doc.expenses[0].custom_exception_approved)
