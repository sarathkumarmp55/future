"""Expense Claims (Plan 4 Task 2): legitimate expense approvers (PD3), the desk/REST guards on
`expense_approver` and `approval_status`, and re-routing open claims after a routing change."""

import json

import frappe
import frappe.client
from frappe.api import v1 as rest
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from future.mobile.tests.seed import ADVANCE_ACCOUNT, EMPLOYEE_USER, HR_USER, MANAGER_USER, run
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.utils import approvers
from future.patches.mobile import reroute_orphaned_expense_claims as patch_module

DOCTYPE = "Expense Claim"
OTHER_APPROVER = "khalid.expense@alnoor.test"  # a legitimate approver once a department lists him
ROLE_HOLDER = "omar.expense@alnoor.test"  # holds Expense Approver, approves nobody's claims
HR_MANAGER = "mariam.expense@alnoor.test"
CHOOSE = "Please choose one of your assigned expense approvers."
STATUS_GUARD = "Only the approver can approve or reject an expense claim."
REROUTED = "Re-routed to the employee's current expense approver"
EMPLOYEE_FIXED = "You cannot change the employee of a request."
MANDATORY = "expense_approver_mandatory_in_expense_claim"
EMPLOYEE_FIELDS = ("expense_approver", "department", "leave_approver", "shift_request_approver")
SEED_USERS = (EMPLOYEE_USER, MANAGER_USER, HR_USER)


def clean_claims(employees) -> None:
	"""Cancel, then delete, the employees' Expense Claims and Employee Advances with whatever
	references them."""
	for doctype in (DOCTYPE, "Employee Advance"):
		for name in frappe.get_all(doctype, {"employee": ("in", employees), "docstatus": 1}, pluck="name"):
			frappe.get_doc(doctype, name).cancel()
		for name in frappe.get_all(doctype, {"employee": ("in", employees)}, pluck="name"):
			frappe.delete_doc(doctype, name, force=1, ignore_permissions=True)
			for ref_doctype, field in (
				("Comment", "reference_name"),
				("Version", "docname"),
				("DocShare", "share_name"),
				("PWA Notification", "reference_document_name"),
				("Notification Log", "document_name"),
				("Error Log", "reference_name"),
				("GL Entry", "voucher_no"),
				("Payment Ledger Entry", "voucher_no"),
			):
				frappe.db.delete(ref_doctype, {field: name})


class ExpenseTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		_ensure_user(OTHER_APPROVER, "Khalid", ["Employee", "Expense Approver"])
		_ensure_user(ROLE_HOLDER, "Omar", ["Employee", "Expense Approver"])
		_ensure_user(HR_MANAGER, "Mariam", ["Employee", "HR Manager"])
		cls.employees = [cls.seed["employee"], cls.seed["manager"], cls.seed["hr_employee"]]
		cls.original = {
			e: frappe.db.get_value("Employee", e, EMPLOYEE_FIELDS, as_dict=True) for e in cls.employees
		}
		cls.roles = {user: set(frappe.get_roles(user)) for user in SEED_USERS}
		cls.mandatory = frappe.db.get_single_value("HR Settings", MANDATORY)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for user in (OTHER_APPROVER, ROLE_HOLDER, HR_MANAGER):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		clean_claims(self.employees)
		frappe.db.set_single_value("HR Settings", MANDATORY, 1)
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		clean_claims(self.employees)
		for employee, values in self.original.items():
			frappe.db.set_value("Employee", employee, dict(values))
		for user, roles in self.roles.items():
			added = set(frappe.get_roles(user)) - roles
			if added:
				frappe.get_doc("User", user).remove_roles(*added)
		frappe.db.set_single_value("HR Settings", MANDATORY, self.mandatory)
		for name in frappe.get_all(
			"Department", {"department_name": ("like", "HR API Expense%")}, pluck="name", order_by="lft desc"
		):
			frappe.db.delete("Department Approver", {"parent": name})
			frappe.db.delete("Department", name)

	def _department(self, label, approvers=(), parent=None):
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Department",
				"department_name": label,
				"company": self.seed["company"],
				"is_group": 1,
				"expense_approvers": [{"approver": a} for a in approvers],
				**({"parent_department": parent} if parent else {}),
			}
		).insert(ignore_permissions=True)
		return doc.name

	def _doc(self, employee=None, approver=MANAGER_USER, **values):
		return frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"employee": employee or self.seed["employee"],
				"company": self.seed["company"],
				"expense_approver": approver,
				"posting_date": nowdate(),
				"expenses": [
					{
						"expense_type": "Travel",
						"expense_date": nowdate(),
						"amount": 12,
						"sanctioned_amount": 12,
					}
				],
				**values,
			}
		)

	def _claim(self, user=EMPLOYEE_USER, employee=None, approver=MANAGER_USER, **values) -> str:
		"""A draft claim inserted by `user` with their own permissions."""
		frappe.set_user(user)
		name = self._doc(employee, approver, **values).insert().name
		frappe.set_user("Administrator")
		return name

	def _approver(self, name):
		return frappe.db.get_value(DOCTYPE, name, "expense_approver")

	def _approval(self, name):
		return frappe.db.get_value(DOCTYPE, name, "approval_status")

	def _set_status_as(self, user, name, status):
		frappe.set_user(user)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.approval_status = status
		# What frappe would let the user write is not the guard's question (HRMS shares the claim
		# with its approver; the decision endpoint saves with ignore_permissions).
		doc.flags.ignore_permissions = True
		doc.save()

	def _rest(self, handler, *args, data=None):
		saved = frappe.local.form_dict
		frappe.local.form_dict = frappe._dict(data=json.dumps(data or {}))
		try:
			return handler(*args)
		finally:
			frappe.local.form_dict = saved


class TestExpenseApprovers(ExpenseTestCase):
	def test_hooks_registered(self):
		events = frappe.get_hooks("doc_events")
		self.assertEqual(
			events[DOCTYPE]["validate"],
			[
				"future.mobile.utils.approvers.validate_expense_approver",
				"future.mobile.utils.approvers.guard_claim_payment_terms",
				"future.mobile.utils.approvers.guard_expense_approval_status",
				"future.mobile.utils.approvers.guard_decided_claim_items",
				# Task 6: the approval chain's guard, appended last.
				"future.mobile.connect.chain.validate",
			],
		)
		# Task 6: the approval chain starts a new claim after the employee guard.
		# Travel policy: travel lines are priced first (future.hr.travel.claim), so the chain starts from
		# the priced lines (their travel approval levels, future.hr.travel.routing).
		claim_hooks = ["future.hr.travel.claim.before_validate", "future.mobile.connect.chain.start"]
		for doctype, after in ((DOCTYPE, claim_hooks), ("Employee Advance", [])):
			with self.subTest(doctype):
				self.assertEqual(
					events[doctype]["before_validate"],
					["future.mobile.utils.approvers.guard_request_employee", *after],
				)

	def test_legitimate_includes_parent_department_rows(self):
		"""Unlike shift approvers (Plan 3 D4), parent departments count: what HRMS offers."""
		parent = self._department("HR API Expense Parent", [OTHER_APPROVER])
		child = self._department("HR API Expense Child", parent=parent)
		employee = self.seed["employee"]
		frappe.db.set_value("Employee", employee, "department", child)
		self.assertEqual(approvers.legitimate_expense_approvers(employee), {MANAGER_USER, OTHER_APPROVER})
		self.assertEqual(approvers.default_expense_approver(employee), MANAGER_USER)  # Employee's own
		frappe.db.set_value("Employee", employee, "expense_approver", None)
		self.assertEqual(approvers.legitimate_expense_approvers(employee), {OTHER_APPROVER})
		# HRMS's own default (the own department's first row) is empty: the nearest parent's.
		self.assertEqual(approvers.default_expense_approver(employee), OTHER_APPROVER)
		frappe.db.set_value("Department", parent, "disabled", 1)
		self.assertEqual(approvers.legitimate_expense_approvers(employee), set())
		self.assertIsNone(approvers.default_expense_approver(employee))
		self.assertEqual(approvers.legitimate_expense_approvers(None), set())

	def test_default_is_the_own_departments_first_row(self):
		dept = self._department("HR API Expense Dept", [OTHER_APPROVER, ROLE_HOLDER])
		employee = self.seed["employee"]
		frappe.db.set_value("Employee", employee, {"department": dept, "expense_approver": None})
		self.assertEqual(approvers.default_expense_approver(employee), OTHER_APPROVER)

	def test_employee_cannot_route_to_colleague(self):
		name = self._claim()
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.expense_approver = HR_USER
		with self.assertRaisesRegex(frappe.ValidationError, CHOOSE):
			doc.save()
		with self.assertRaisesRegex(frappe.ValidationError, CHOOSE):
			self._doc(approver=HR_USER).insert()
		with self.assertRaisesRegex(frappe.ValidationError, CHOOSE):
			self._rest(rest.update_doc, DOCTYPE, name, data={"expense_approver": HR_USER})
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "يرجى اختيار أحد معتمدي المصروفات المعيّنين لك."):
			self._doc(approver=HR_USER).insert()
		frappe.local.lang = "en"
		frappe.set_user("Administrator")
		self.assertEqual(self._approver(name), MANAGER_USER)
		# An unchanged approver is not re-checked on other edits.
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.remark = "Taxi to the client"
		doc.save()

	def test_empty_approver_when_mandatory(self):
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.ValidationError, CHOOSE):
			self._doc(approver=None).insert()
		frappe.set_user("Administrator")
		frappe.db.set_single_value("HR Settings", MANDATORY, 0)
		frappe.set_user(EMPLOYEE_USER)
		name = self._doc(approver=None).insert().name
		self.assertFalse(self._approver(name))

	def test_hr_may_route_anywhere(self):
		name = self._claim()
		frappe.set_user(HR_MANAGER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.expense_approver = ROLE_HOLDER
		doc.save()
		self.assertEqual(self._approver(name), ROLE_HOLDER)

	def test_salim_cannot_insert_own_claim_approved(self):
		"""salim holds Expense Approver (permlevel-1 write on approval_status) and approves fatma's
		claims; his own claim may not start out decided, whoever it is routed to."""
		frappe.db.set_value("Employee", self.seed["manager"], "expense_approver", OTHER_APPROVER)
		for status in ("Approved", "Rejected"):
			with self.subTest(status):
				frappe.set_user(MANAGER_USER)
				with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
					self._doc(self.seed["manager"], OTHER_APPROVER, approval_status=status).insert()
				with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
					self._rest(
						rest.create_doc,
						DOCTYPE,
						data=self._doc(
							self.seed["manager"], OTHER_APPROVER, approval_status=status
						).as_dict(),
					)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(
			frappe.ValidationError, "يمكن للمعتمد فقط اعتماد مطالبة المصروفات أو رفضها."
		):
			self._doc(self.seed["manager"], OTHER_APPROVER, approval_status="Approved").insert()
		frappe.local.lang = "en"
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["manager"]}))
		# A draft is fine.
		self._claim(MANAGER_USER, self.seed["manager"], OTHER_APPROVER)

	def test_unrouted_expense_approver_cannot_change_status(self):
		"""The role alone (HRMS: every claim, no routing condition) does not make a decider."""
		name = self._claim()
		paths = {
			"rest update": lambda: self._rest(
				rest.update_doc, DOCTYPE, name, data={"approval_status": "Approved"}
			),
			"client.set_value": lambda: frappe.client.set_value(DOCTYPE, name, "approval_status", "Approved"),
			"save": lambda: self._set_status_as(ROLE_HOLDER, name, "Rejected"),
		}
		for label, write in paths.items():
			with self.subTest(label):
				frappe.set_user(ROLE_HOLDER)
				with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
					write()
				frappe.set_user("Administrator")
				self.assertEqual(self._approval(name), "Draft")
		# Nor may the employee decide their own claim, even as one of their own legitimate approvers.
		frappe.db.set_value("Employee", self.seed["employee"], "expense_approver", EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
			self._set_status_as(EMPLOYEE_USER, name, "Approved")
		frappe.set_user("Administrator")
		self.assertEqual(self._approval(name), "Draft")

	def test_legitimate_approver_change_passes_guard(self):
		name = self._claim()
		self._set_status_as(MANAGER_USER, name, "Approved")
		frappe.set_user("Administrator")
		self.assertEqual(self._approval(name), "Approved")
		self._set_status_as(HR_USER, name, "Rejected")  # HR: a privileged role
		frappe.set_user("Administrator")
		self.assertEqual(self._approval(name), "Rejected")
		# A department approver (inherited from a parent department) is legitimate too.
		parent = self._department("HR API Expense Parent", [OTHER_APPROVER])
		child = self._department("HR API Expense Child", parent=parent)
		frappe.db.set_value("Employee", self.seed["employee"], "department", child)
		self._set_status_as(OTHER_APPROVER, name, "Approved")
		frappe.set_user("Administrator")
		self.assertEqual(self._approval(name), "Approved")

	def test_status_guard_matches_can_decide(self):
		"""The guard admits exactly can_decide_expense's approver path: the Expense Approver role,
		a legitimate approver of the employee, on a claim routed to a legitimate approver."""
		name = self._claim()
		parent = self._department("HR API Expense Parent", [OTHER_APPROVER])
		frappe.db.set_value("Employee", self.seed["employee"], "department", parent)
		# Legitimate (a department row) but without the role.
		frappe.get_doc("User", OTHER_APPROVER).remove_roles("Expense Approver")
		self.addCleanup(lambda: frappe.get_doc("User", OTHER_APPROVER).add_roles("Expense Approver"))
		with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
			self._set_status_as(OTHER_APPROVER, name, "Approved")
		frappe.set_user("Administrator")
		frappe.get_doc("User", OTHER_APPROVER).add_roles("Expense Approver")
		self._set_status_as(OTHER_APPROVER, name, "Approved")
		frappe.set_user("Administrator")
		self.assertEqual(self._approval(name), "Approved")
		# The role and legitimate, on a claim still routed to someone no longer legitimate.
		other = self._claim()
		frappe.db.set_value(DOCTYPE, other, "expense_approver", ROLE_HOLDER)
		with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
			self._set_status_as(MANAGER_USER, other, "Rejected")
		frappe.set_user("Administrator")
		self.assertEqual(self._approval(other), "Draft")

	def test_can_decide_expense(self):
		employee = self.seed["employee"]
		routed = frappe._dict(employee=employee, expense_approver=MANAGER_USER)
		self.assertTrue(approvers.can_decide_expense(MANAGER_USER, routed))
		self.assertTrue(
			approvers.can_decide_expense(HR_USER, frappe._dict(routed, expense_approver=ROLE_HOLDER))
		)
		# Routed outside the legitimate approvers (forged or stale): nobody but HR.
		self.assertFalse(
			approvers.can_decide_expense(MANAGER_USER, frappe._dict(routed, expense_approver=ROLE_HOLDER))
		)
		# The role without the routing, and the routing without the role.
		self.assertFalse(
			approvers.can_decide_expense(ROLE_HOLDER, frappe._dict(routed, expense_approver=ROLE_HOLDER))
		)
		frappe.db.set_value("Employee", employee, "expense_approver", EMPLOYEE_USER)
		self.assertNotIn("Expense Approver", frappe.get_roles(EMPLOYEE_USER))
		self.assertFalse(
			approvers.can_decide_expense(EMPLOYEE_USER, frappe._dict(routed, expense_approver=EMPLOYEE_USER))
		)
		frappe.db.set_value("Employee", employee, "expense_approver", MANAGER_USER)
		cache = {}
		self.assertTrue(approvers.can_decide_expense(MANAGER_USER, routed, cache))
		self.assertEqual(cache, {employee: {MANAGER_USER}})

	def test_hr_branch_honours_user_permissions(self):
		"""HR decides only the claims frappe lets them read (hr_may_open): an HR user restricted by an
		Employee User Permission to their own records decides nobody else's."""
		name = self._claim()
		doc = frappe.get_doc(DOCTYPE, name)
		self.assertTrue(approvers.can_decide_expense(HR_MANAGER, doc))
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": HR_MANAGER,
				"allow": "Employee",
				"for_value": self.seed["hr_employee"],
				"apply_to_all_doctypes": 1,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.clear_cache, user=HR_MANAGER)
		self.addCleanup(frappe.db.delete, "User Permission", {"user": HR_MANAGER})
		frappe.clear_cache(user=HR_MANAGER)
		self.assertFalse(approvers.can_decide_expense(HR_MANAGER, doc))

	def test_employee_of_a_claim_or_advance_is_fixed(self):
		claim = self._claim()
		frappe.set_user(EMPLOYEE_USER)
		advance = (
			frappe.get_doc(
				{
					"doctype": "Employee Advance",
					"employee": self.seed["employee"],
					"company": self.seed["company"],
					"posting_date": nowdate(),
					"purpose": "Client visit",
					"advance_amount": 50,
					"currency": "OMR",
					"exchange_rate": 1,
					"advance_account": ADVANCE_ACCOUNT,
				}
			)
			.insert()
			.name
		)
		for doctype, name in ((DOCTYPE, claim), ("Employee Advance", advance)):
			for user in (EMPLOYEE_USER, MANAGER_USER):
				with self.subTest(doctype=doctype, user=user):
					frappe.set_user(user)
					doc = frappe.get_doc(doctype, name)
					doc.employee = self.seed["hr_employee"]
					doc.flags.ignore_permissions = True  # a site without Employee User Permissions
					with self.assertRaisesRegex(frappe.ValidationError, EMPLOYEE_FIXED):
						doc.save()
					frappe.set_user("Administrator")
					self.assertEqual(frappe.db.get_value(doctype, name, "employee"), self.seed["employee"])


class TestExpenseRerouting(ExpenseTestCase):
	"""When HR changes who approves an employee's claims, open claims follow (as leave and shift)."""

	def _as_hr(self, doctype, name, change, user=HR_MANAGER):
		frappe.set_user(user)
		doc = frappe.get_doc(doctype, name)
		change(doc)
		doc.save()
		frappe.set_user("Administrator")

	def _rerouted_comments(self, name):
		return frappe.get_all(
			"Comment",
			{"reference_doctype": DOCTYPE, "reference_name": name, "content": REROUTED},
			pluck="comment_email",
		)

	def _shared_with(self, name):
		return frappe.get_all("DocShare", {"share_doctype": DOCTYPE, "share_name": name}, pluck="user")

	def test_reroute_after_hr_changes_approver(self):
		name = self._claim()
		decided = self._claim()
		doc = frappe.get_doc(DOCTYPE, decided)
		doc.approval_status = "Rejected"
		doc.submit()
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("expense_approver", HR_USER), HR_USER)

		self.assertEqual(self._approver(name), HR_USER)
		self.assertEqual(self._approver(decided), MANAGER_USER)  # submitted: untouched
		self.assertEqual(self._rerouted_comments(name), [HR_USER])
		self.assertEqual(self._rerouted_comments(decided), [])
		self.assertNotIn(MANAGER_USER, self._shared_with(name))
		self.assertEqual(approvers.audit_expense_routing(), [])

	def test_decided_but_unsubmitted_claim_is_not_open(self):
		name = self._claim()
		self._set_status_as(MANAGER_USER, name, "Approved")
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("expense_approver", OTHER_APPROVER))
		self.assertEqual(self._approver(name), MANAGER_USER)

	def test_reroute_notifies_the_new_approver(self):
		name = self._claim()
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("expense_approver", OTHER_APPROVER))
		rows = frappe.get_all(
			"PWA Notification",
			{"reference_document_type": DOCTYPE, "reference_document_name": name, "to_user": OTHER_APPROVER},
			["from_user", "message"],
		)
		self.assertEqual(
			[(r.from_user, r.message) for r in rows],
			[
				(
					EMPLOYEE_USER,
					f"<strong>Fatma Al-Balushi</strong> raised a new <strong>Expense Claim</strong> "
					f"for approval: {name}",
				)
			],
		)

	def test_leave_routing_change_leaves_claims_alone(self):
		name = self._claim()
		frappe.db.set_value(DOCTYPE, name, "expense_approver", ROLE_HOLDER)  # misrouted
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("leave_approver", OTHER_APPROVER))
		self.assertEqual(self._approver(name), ROLE_HOLDER)

	def test_department_approver_change_moves_open_claim(self):
		dept = self._department("HR API Expense Dept", [MANAGER_USER])
		frappe.db.set_value("Employee", self.seed["employee"], {"department": dept, "expense_approver": None})
		name = self._claim()
		self._as_hr("Department", dept, lambda d: d.set("expense_approvers", [{"approver": OTHER_APPROVER}]))
		self.assertEqual(self._approver(name), OTHER_APPROVER)
		self.assertEqual(self._rerouted_comments(name), [HR_MANAGER])

	def test_parent_department_change_moves_open_claim(self):
		"""Expense approvers are inherited, so a parent department's rows matter too."""
		parent = self._department("HR API Expense Parent", [MANAGER_USER])
		child = self._department("HR API Expense Child", parent=parent)
		frappe.db.set_value(
			"Employee", self.seed["employee"], {"department": child, "expense_approver": None}
		)
		name = self._claim()
		self._as_hr(
			"Department", parent, lambda d: d.set("expense_approvers", [{"approver": OTHER_APPROVER}])
		)
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_department_approver_row_deleted_on_its_own(self):
		dept = self._department("HR API Expense Dept", [MANAGER_USER, OTHER_APPROVER])
		frappe.db.set_value("Employee", self.seed["employee"], {"department": dept, "expense_approver": None})
		name = self._claim()
		row = frappe.db.get_value(
			"Department Approver",
			{"parent": dept, "parentfield": "expense_approvers", "approver": MANAGER_USER},
		)
		frappe.set_user(HR_MANAGER)
		frappe.client.delete("Department Approver", row)
		frappe.set_user("Administrator")
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_employee_department_move_moves_open_claim(self):
		old = self._department("HR API Expense Old", [MANAGER_USER])
		new = self._department("HR API Expense New", [OTHER_APPROVER])
		frappe.db.set_value("Employee", self.seed["employee"], {"department": old, "expense_approver": None})
		name = self._claim()
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("department", new))
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_merge_moves_claims_of_moved_employees(self):
		dept = self._department("HR API Expense Dept", [MANAGER_USER])
		target = self._department("HR API Expense Target", [OTHER_APPROVER])
		frappe.db.set_value("Employee", self.seed["employee"], {"department": dept, "expense_approver": None})
		name = self._claim()
		frappe.set_user(HR_MANAGER)
		frappe.rename_doc("Department", dept, target, merge=True, rebuild_search=False, show_alert=False)
		frappe.set_user("Administrator")
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_no_legitimate_approver_left_keeps_the_claim(self):
		name = self._claim()
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("expense_approver", None))
		self.assertEqual(self._approver(name), MANAGER_USER)
		self.assertEqual(self._rerouted_comments(name), [])
		frappe.set_user(HR_MANAGER)
		audit = {r["name"]: r for r in approvers.audit_expense_routing()}
		self.assertTrue(audit[name]["misrouted"])

	def test_rerouting_needs_a_privileged_context(self):
		name = self._claim()
		frappe.db.set_value(DOCTYPE, name, "expense_approver", ROLE_HOLDER)  # misrouted
		for user in (EMPLOYEE_USER, MANAGER_USER, ROLE_HOLDER):
			frappe.set_user(user)
			self.assertEqual(
				approvers.reroute_open_claims([self.seed["employee"]]), {"moved": [], "failed": []}
			)
		frappe.set_user(HR_MANAGER)
		self.assertEqual(
			approvers.reroute_open_claims([self.seed["employee"]]), {"moved": [name], "failed": []}
		)
		self.assertEqual(self._approver(name), MANAGER_USER)

	def test_one_claim_that_cannot_be_saved_does_not_fail_hrs_save(self):
		good = self._claim()
		bad = self._claim()
		frappe.db.set_value(DOCTYPE, bad, "payable_account", "HR API Missing Account")
		frappe.clear_messages()
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("expense_approver", OTHER_APPROVER))
		self.assertEqual(self._approver(good), OTHER_APPROVER)
		self.assertEqual(self._approver(bad), MANAGER_USER)
		self.assertTrue(frappe.db.exists("Error Log", {"reference_doctype": DOCTYPE, "reference_name": bad}))
		messages = [json.loads(m) if isinstance(m, str) else m for m in frappe.local.message_log]
		notes = [m for m in messages if m.get("title") == "Some expense claims were not re-routed"]
		self.assertEqual(len(notes), 1, messages)
		self.assertIn(bad, notes[0]["message"])
		self.assertNotIn(good, notes[0]["message"])

	def test_patch_moves_existing_orphans_once(self):
		recent, bad, old = self._claim(), self._claim(), self._claim()
		long_ago = add_days(nowdate(), -(patch_module.POSTED_DAYS_AGO + 30))
		frappe.db.set_value(DOCTYPE, old, "posting_date", long_ago)
		frappe.db.set_value(DOCTYPE, bad, "payable_account", "HR API Missing Account")
		for name in (recent, bad, old):
			frappe.db.set_value(DOCTYPE, name, "expense_approver", ROLE_HOLDER)  # orphaned
		frappe.set_user(EMPLOYEE_USER)  # in_patch is the privileged context, whoever runs it
		frappe.flags.in_patch = True
		try:
			patch_module.execute()
			patch_module.execute()  # idempotent
		finally:
			frappe.flags.in_patch = False
		frappe.set_user("Administrator")
		self.assertEqual(self._approver(recent), MANAGER_USER)
		self.assertEqual(len(self._rerouted_comments(recent)), 1)
		self.assertEqual(self._approver(bad), ROLE_HOLDER)
		self.assertTrue(frappe.db.exists("Error Log", {"reference_doctype": DOCTYPE, "reference_name": bad}))
		self.assertEqual(self._approver(old), ROLE_HOLDER)
		self.assertEqual(self._rerouted_comments(old), [])
		frappe.set_user(HR_MANAGER)
		audit = {r["name"]: r for r in approvers.audit_expense_routing()}
		self.assertEqual(set(audit), {bad, old})

	def test_patch_not_run_on_migrate(self):
		"""Edfuture: it rewrites live drafts' approvers and emails them, so it is run by hand only."""
		patches = frappe.get_file_items(frappe.get_app_path("future", "patches.txt"))
		self.assertNotIn("future.patches.mobile.reroute_orphaned_expense_claims", patches)

	# --- audit

	def test_audit_lists_misrouted(self):
		good, misrouted, shared, decided = self._claim(), self._claim(), self._claim(), self._claim()
		frappe.db.set_value(DOCTYPE, misrouted, "expense_approver", ROLE_HOLDER)  # forged
		frappe.share.add_docshare(
			DOCTYPE, shared, ROLE_HOLDER, submit=1, flags={"ignore_share_permission": True}
		)
		frappe.db.set_value(
			DOCTYPE, decided, {"expense_approver": ROLE_HOLDER, "approval_status": "Rejected"}
		)
		frappe.set_user(HR_MANAGER)
		rows = {r["name"]: r for r in approvers.audit_expense_routing()}
		self.assertEqual(set(rows), {misrouted, shared})
		self.assertEqual(
			set(rows[misrouted]),
			{
				"name",
				"employee",
				"employee_name",
				"expense_approver",
				"legitimate_approvers",
				"misrouted",
				"self_routed",
				"foreign_shares",
			},
		)
		self.assertIs(rows[misrouted]["misrouted"], True)
		self.assertEqual(rows[misrouted]["expense_approver"], ROLE_HOLDER)
		self.assertEqual(rows[misrouted]["legitimate_approvers"], [MANAGER_USER])
		self.assertIs(rows[shared]["misrouted"], False)
		self.assertEqual(rows[shared]["foreign_shares"], [ROLE_HOLDER])
		self.assertNotIn(good, rows)

	def test_audit_is_for_hr_and_system_managers_only(self):
		self.assertIn(approvers.audit_expense_routing, frappe.whitelisted)
		for user in (EMPLOYEE_USER, ROLE_HOLDER):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				approvers.audit_expense_routing()
		frappe.set_user(HR_MANAGER)
		self.assertEqual(approvers.audit_expense_routing(), [])
