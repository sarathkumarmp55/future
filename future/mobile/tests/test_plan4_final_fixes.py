"""Plan 4 final review fixes (api): I1 the app never decides a claim carrying taxes, advances, a
payment or another payable account, which only HR or finance may set; I2 no request is routed to
its own applicant (expense, leave, shift: defaults, creates, guards, re-routing, audits); I3 the
payslip access audit; I5 payslips' rounded_total and rounding_disabled; the receipts filter (M3) and advance totals per
currency (M2)."""

import os
from unittest.mock import patch

import frappe
import frappe.client
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate
from hrms.hr.doctype.expense_claim.expense_claim import get_advances

from future.mobile.api.v1 import advance, approvals, expense, leave, payslip, requests, shift
from future.mobile.kinds import get_kind
from future.mobile.kinds.advance import advance_totals
from future.mobile.kinds.expense import check_desk_only
from future.mobile.tests.payments import pay
from future.mobile.tests.seed import (
	COMPANY,
	EMPLOYEE_USER,
	EVENING_SHIFT,
	EXPENSE_PAYABLE_ACCOUNT,
	HR_USER,
	MANAGER_USER,
	run,
)
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_approvals_expense import clean_advances, clean_journal_entries
from future.mobile.tests.test_expense import fixture, item
from future.mobile.tests.test_expense_routing import clean_claims
from future.mobile.tests.test_leave import _free_week
from future.mobile.tests.test_payslip import set_payslip_admin_roles
from future.mobile.tests.test_shift_requests import clean_shift_requests
from future.mobile.utils import approvers, payslip_access

DOCTYPE = "Expense Claim"
OTHER = "khalid.final@alnoor.test"  # Expense / Leave Approver, listed in the test departments
ACCOUNTANT = "nasser.final@alnoor.test"  # Accounts User, nobody's approver
DESK_ONLY = "This claim has taxes, advances or a payment set. Decide it in the desk."
DESK_ONLY_AR = "تتضمن هذه المطالبة ضرائب أو سلفًا أو دفعة محددة. اتخذ القرار بشأنها من سطح المكتب."
PAYMENT_GUARD = "Only HR or finance can set taxes, a payment or the payable account on an expense claim."
SELF_ROUTING = "You cannot be the approver of your own request."
NO_EXPENSE_APPROVER = "No expense approver is set for you. Contact HR."
NO_LEAVE_APPROVER = "No leave approver is set for you. Contact HR."
NO_SHIFT_APPROVER = "No shift request approver is set for you. Contact HR."
RECEIPT_DENIED = "You cannot view this receipt."
EMPLOYEE_FIELDS = ("expense_approver", "leave_approver", "shift_request_approver", "department")
SETTINGS = (
	("HR Settings", "leave_approver_mandatory_in_leave_application"),
	("HR Settings", "expense_approver_mandatory_in_expense_claim"),
	("Payroll Settings", "disable_rounded_total"),
)
DEPARTMENT_PREFIX = "HR API Final"
PAYROLL_ROLE = "HR API Payroll Officer"
LWP = "Leave Without Pay"


class TestPlan4FinalFixes(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		_ensure_user(OTHER, "Khalid", ["Employee", "Expense Approver", "Leave Approver"])
		_ensure_user(ACCOUNTANT, "Nasser", ["Employee", "Accounts User"])
		cls.employees = [cls.seed["employee"], cls.seed["manager"], cls.seed["hr_employee"]]
		cls.original = {
			e: frappe.db.get_value("Employee", e, EMPLOYEE_FIELDS, as_dict=True) for e in cls.employees
		}
		cls.settings = {(d, f): frappe.db.get_single_value(d, f) for d, f in SETTINGS}

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for user in (OTHER, ACCOUNTANT):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		getattr(frappe.local, "request_cache", {}).clear()
		frappe.local.response = frappe._dict()
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		self._clean()
		for employee, values in self.original.items():
			frappe.db.set_value("Employee", employee, dict(values))
		for (doctype, field), value in self.settings.items():
			frappe.db.set_single_value(doctype, field, value)
		for name in frappe.get_all(
			"Department",
			{"department_name": ("like", f"{DEPARTMENT_PREFIX}%")},
			pluck="name",
			order_by="lft desc",
		):
			frappe.db.delete("Department Approver", {"parent": name})
			frappe.db.delete("Department", name)
		frappe.local.response = frappe._dict()

	def _clean(self):
		names = frappe.get_all(DOCTYPE, {"employee": ("in", self.employees)}, pluck="name")
		clean_journal_entries(DOCTYPE, names)
		clean_advances(self.employees)
		clean_claims(self.employees)
		for name in names:
			for f in frappe.get_all(
				"File", {"attached_to_doctype": DOCTYPE, "attached_to_name": name}, pluck="name"
			):
				frappe.delete_doc("File", f, force=1, ignore_permissions=True)
		clean_shift_requests(self.employees)
		for name in frappe.get_all(
			"Leave Application", {"employee": ("in", self.employees), "docstatus": 0}, pluck="name"
		):
			frappe.delete_doc("Leave Application", name, force=1, ignore_permissions=True)

	# --- helpers

	def _claim(self, user=EMPLOYEE_USER, employee=None) -> str:
		frappe.set_user(user)
		name = expense._create(
			employee or self.seed["employee"], [item()], "Visit", "", [fixture("receipt.png")]
		)["name"]
		frappe.set_user("Administrator")
		return name

	def _department(self, label, table, users) -> str:
		frappe.set_user("Administrator")
		return (
			frappe.get_doc(
				{
					"doctype": "Department",
					"department_name": f"{DEPARTMENT_PREFIX} {label}",
					"company": COMPANY,
					"is_group": 1,
					table: [{"approver": u} for u in users],
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _tax_account(self) -> str:
		return frappe.db.get_value(
			"Account", {"company": COMPANY, "is_group": 0, "root_type": "Expense"}, "name"
		)

	def _add_tax(self, name, user, rate=100, **flags):
		frappe.set_user(user)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.append("taxes", {"account_head": self._tax_account(), "rate": rate, "description": "Tax"})
		doc.flags.update(flags)
		doc.save()
		frappe.set_user("Administrator")

	def _gl(self, name) -> int:
		return frappe.db.count("GL Entry", {"voucher_type": DOCTYPE, "voucher_no": name, "is_cancelled": 0})

	# --- I1: taxes, advances, payment and payable account

	def test_employee_and_approver_cannot_set_payment_terms(self):
		name = self._claim()
		other_payable = frappe.db.get_value(
			"Account",
			{
				"company": COMPANY,
				"account_type": "Payable",
				"is_group": 0,
				"name": ("!=", EXPENSE_PAYABLE_ACCOUNT),
			},
			"name",
		)
		changes = {
			"taxes": lambda d: d.append(
				"taxes", {"account_head": self._tax_account(), "rate": 100, "description": "Tax"}
			),
			"is_paid": lambda d: d.update({"is_paid": 1, "mode_of_payment": "Cash"}),
			"mode_of_payment": lambda d: d.update({"mode_of_payment": "Cash"}),
		}
		if other_payable:
			changes["payable_account"] = lambda d: d.update({"payable_account": other_payable})
		for user in (EMPLOYEE_USER, MANAGER_USER):  # the employee, and her approver
			for label, change in changes.items():
				with self.subTest(user=user, change=label):
					frappe.set_user(user)
					doc = frappe.get_doc(DOCTYPE, name)
					change(doc)
					with self.assertRaisesRegex(frappe.ValidationError, f"^{PAYMENT_GUARD}$"):
						doc.save()
		# REST-shaped paths save too.
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.ValidationError, f"^{PAYMENT_GUARD}$"):
			frappe.client.set_value(DOCTYPE, name, "is_paid", 1)
		frappe.set_user("Administrator")
		row = frappe.db.get_value(DOCTYPE, name, ["is_paid", "mode_of_payment"], as_dict=True)
		self.assertEqual((row.is_paid, row.mode_of_payment), (0, None))
		self.assertEqual(frappe.db.count("Expense Taxes and Charges", {"parent": name}), 0)
		# Editing what is not a payment term is unaffected.
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.remark = "Client visit, Sohar"
		doc.save()

	def test_new_claim_cannot_carry_payment_terms(self):
		"""Taxes, "is paid" and a mode of payment on a new claim, outside HR and finance. Allocated
		advances are the employee's (HRMS's desk form fills them in; HRMS validates them)."""
		frappe.set_user(EMPLOYEE_USER)
		base = {
			"doctype": DOCTYPE,
			"employee": self.seed["employee"],
			"company": COMPANY,
			"payable_account": EXPENSE_PAYABLE_ACCOUNT,
		}
		approvers.guard_claim_payment_terms(frappe.get_doc(dict(base)))  # the app's own create
		approvers.guard_claim_payment_terms(frappe.get_doc(dict(base, payable_account=None)))
		advances = [{"employee_advance": "HR-EAD-X", "allocated_amount": 5}]
		approvers.guard_claim_payment_terms(frappe.get_doc(dict(base, advances=advances)))
		taxes = [{"account_head": self._tax_account(), "rate": 0, "tax_amount": 5}]
		for values in ({"taxes": taxes}, {"is_paid": 1}, {"mode_of_payment": "Cash"}):
			with self.subTest(values=values), self.assertRaisesRegex(frappe.ValidationError, PAYMENT_GUARD):
				approvers.guard_claim_payment_terms(frappe.get_doc(dict(base, **values)))
		frappe.set_user("Administrator")  # a system context
		approvers.guard_claim_payment_terms(frappe.get_doc(dict(base, taxes=taxes)))

	def test_employee_claim_with_advances_saves_and_goes_to_the_desk(self):
		"""An employee's claim with an allocated advance (as HRMS's desk form fills it in) saves; the
		app then offers no decision on it, and act refuses with the desk sentence."""
		frappe.set_user(EMPLOYEE_USER)
		paid = advance.create("Fuel", "20.000")["name"]
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Employee Advance", paid)
		doc.submit()
		pay("Employee Advance", paid)
		name = self._claim()
		frappe.set_user(EMPLOYEE_USER)
		claim = frappe.get_doc(DOCTYPE, name)
		# HRMS 16's form fills the row with get_advances (advance account and payment reference).
		[row] = get_advances(claim.as_dict(), advance_id=paid)
		self.assertEqual((row.advance_paid, row.unclaimed_amount), (20, 20))
		skip = {"name", "parent", "parentfield", "parenttype", "idx", "doctype"}
		claim.append(
			"advances",
			{**{k: v for k, v in row.as_dict().items() if k not in skip}, "allocated_amount": 5},
		)
		claim.save()  # not refused: advances are the employee's
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "total_advance_amount"), 5)
		frappe.set_user(MANAGER_USER)
		detail = approvals.get("expense", name)
		self.assertIs(detail["decidable_in_app"], False)
		self.assertEqual(detail["not_decidable_reason"], DESK_ONLY)
		self.assertEqual((detail["actions"], detail["action_details"]), ([], []))
		with self.assertRaisesRegex(frappe.ValidationError, f"^{DESK_ONLY}$"):
			approvals.act("expense", name, "approve")
		frappe.local.lang = "ar"
		self.assertEqual(approvals.get("expense", name)["not_decidable_reason"], DESK_ONLY_AR)
		frappe.local.lang = "en"
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "docstatus"), 0)

	def test_approvals_get_decidable_flag(self):
		plain, taxed = self._claim(), self._claim()
		self._add_tax(taxed, HR_USER)
		frappe.set_user(MANAGER_USER)
		detail = approvals.get("expense", plain)
		self.assertIs(detail["decidable_in_app"], True)
		self.assertIsNone(detail["not_decidable_reason"])
		self.assertEqual(detail["actions"], ["approve", "reject"])
		detail = approvals.get("expense", taxed)
		self.assertIs(detail["decidable_in_app"], False)
		self.assertEqual(detail["not_decidable_reason"], DESK_ONLY)
		self.assertEqual((detail["actions"], detail["action_details"]), ([], []))
		# Every other kind: always decidable in the app.
		for key in ("leave", "attendance", "shift", "advance"):
			with self.subTest(key):
				self.assertIsNone(get_kind(key).not_decidable_reason(frappe._dict(name="X")))

	def test_hr_and_finance_may_set_payment_terms(self):
		name = self._claim()
		self._add_tax(name, HR_USER)
		self.assertEqual(frappe.db.count("Expense Taxes and Charges", {"parent": name}), 1)
		# Finance (on a claim not their own), with or without write by role.
		frappe.set_user(ACCOUNTANT)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.mode_of_payment = "Cash"
		doc.flags.ignore_permissions = True
		doc.save()
		# The employee can still edit the rest of a claim HR set taxes on.
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.remark = "Edited"
		doc.save()

	def test_app_refuses_to_decide_a_taxed_claim(self):
		name = self._claim()
		self._add_tax(name, HR_USER, rate=0)  # a fixed tax would post even on a rejection
		frappe.db.set_value(
			"Expense Taxes and Charges", {"parent": name}, "tax_amount", 5, update_modified=False
		)
		for user in (MANAGER_USER, HR_USER):
			frappe.set_user(user)
			for decision, reason in (("approve", ""), ("reject", "No")):
				with self.subTest(user=user, decision=decision):
					with self.assertRaisesRegex(frappe.ValidationError, f"^{DESK_ONLY}$"):
						approvals.act("expense", name, decision, reason=reason)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, f"^{DESK_ONLY_AR}$"):
			approvals.act("expense", name, "approve")
		frappe.local.lang = "en"
		# The workflow path refuses too, before anything is written.
		frappe.set_user(MANAGER_USER)
		with self.assertRaisesRegex(frappe.ValidationError, f"^{DESK_ONLY}$"):
			get_kind("expense").apply_workflow_action(frappe.get_doc(DOCTYPE, name), "Approve", False)
		frappe.set_user("Administrator")
		row = frappe.db.get_value(DOCTYPE, name, ["docstatus", "approval_status"], as_dict=True)
		self.assertEqual((row.docstatus, row.approval_status), (0, "Draft"))
		self.assertEqual(self._gl(name), 0)

	def test_app_refuses_paid_claim_and_decides_plain_ones(self):
		paid, plain = self._claim(), self._claim()
		frappe.set_user(HR_USER)
		doc = frappe.get_doc(DOCTYPE, paid)
		doc.update({"is_paid": 1, "mode_of_payment": "Cash"})
		doc.save()
		frappe.set_user(MANAGER_USER)
		with self.assertRaisesRegex(frappe.ValidationError, f"^{DESK_ONLY}$"):
			approvals.act("expense", paid, "approve")
		approvals.act("expense", plain, "approve")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, plain, "docstatus"), 1)
		self.assertGreater(self._gl(plain), 0)

	def test_check_desk_only(self):
		base = frappe._dict(company=COMPANY, payable_account=EXPENSE_PAYABLE_ACCOUNT, taxes=[], advances=[])
		check_desk_only(base)
		check_desk_only(frappe._dict(base, payable_account=None))
		check_desk_only(frappe._dict(base, advances=[frappe._dict(allocated_amount=0)]))
		for values in (
			{"taxes": [frappe._dict(rate=0, tax_amount=0)]},
			{"advances": [frappe._dict(allocated_amount=1)]},
			{"is_paid": 1},
			{"mode_of_payment": "Cash"},
			{"payable_account": "Some Other Payable - ANT"},
		):
			with self.subTest(values=values), self.assertRaisesRegex(frappe.ValidationError, DESK_ONLY):
				check_desk_only(frappe._dict(base, **values))

	# --- I2: never routed to the applicant

	def test_expense_default_skips_the_applicant(self):
		manager = self.seed["manager"]
		dept = self._department("Exp", "expense_approvers", [MANAGER_USER, OTHER])
		frappe.db.set_value("Employee", manager, {"department": dept, "expense_approver": MANAGER_USER})
		self.assertIn(MANAGER_USER, approvers.legitimate_expense_approvers(manager))
		self.assertEqual(approvers.default_expense_approver(manager), OTHER)
		frappe.db.set_value("Employee", manager, "expense_approver", None)  # row 1 is salim himself
		self.assertEqual(approvers.default_expense_approver(manager), OTHER)
		name = self._claim(MANAGER_USER, manager)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "expense_approver"), OTHER)
		frappe.set_user(MANAGER_USER)
		self.assertEqual(expense.options()["approver"]["user"], OTHER)
		# Routing it to himself afterwards (desk, REST) is refused.
		doc = frappe.get_doc(DOCTYPE, name)
		doc.expense_approver = MANAGER_USER
		with self.assertRaisesRegex(frappe.ValidationError, f"^{SELF_ROUTING}$"):
			doc.save()
		# With nobody else left, the create is refused.
		frappe.set_user("Administrator")
		frappe.db.delete("Department Approver", {"parent": dept, "approver": OTHER})
		frappe.db.set_value("Employee", manager, "expense_approver", MANAGER_USER)
		self.assertIsNone(approvers.default_expense_approver(manager))
		frappe.set_user(MANAGER_USER)
		self.assertIsNone(expense.options()["approver"])
		with self.assertRaisesRegex(frappe.ValidationError, f"^{NO_EXPENSE_APPROVER}$"):
			expense._create(manager, [item()], "", "", [])

	def test_leave_default_skips_the_applicant(self):
		frappe.db.set_single_value("HR Settings", "leave_approver_mandatory_in_leave_application", 1)
		manager = self.seed["manager"]
		dept = self._department("Leave", "leave_approvers", [MANAGER_USER, OTHER])
		frappe.db.set_value("Employee", manager, {"department": dept, "leave_approver": MANAGER_USER})
		self.assertEqual(approvers.default_leave_approver(manager), OTHER)
		monday = _free_week(self.seed)
		frappe.set_user(MANAGER_USER)
		self.assertEqual(leave._approver(manager)["user"], OTHER)
		name = leave.apply(LWP, str(monday), str(monday))["name"]
		self.assertEqual(frappe.db.get_value("Leave Application", name, "leave_approver"), OTHER)
		frappe.set_user("Administrator")
		frappe.db.delete("Department Approver", {"parent": dept, "approver": OTHER})
		self.assertIsNone(approvers.default_leave_approver(manager))
		frappe.set_user(MANAGER_USER)
		with self.assertRaisesRegex(frappe.ValidationError, f"^{NO_LEAVE_APPROVER}$"):
			leave.apply(LWP, str(add_days(monday, 1)), str(add_days(monday, 1)))

	def test_shift_default_skips_the_applicant(self):
		manager = self.seed["manager"]
		dept = self._department("Shift", "shift_request_approver", [MANAGER_USER, OTHER])
		frappe.db.set_value("Employee", manager, {"department": dept, "shift_request_approver": MANAGER_USER})
		self.assertEqual(approvers.default_shift_approver(manager), OTHER)
		day = str(_free_week(self.seed))
		frappe.set_user(MANAGER_USER)
		name = shift.request_create(EVENING_SHIFT, day, day)["name"]
		self.assertEqual(frappe.db.get_value("Shift Request", name, "approver"), OTHER)
		doc = frappe.get_doc("Shift Request", name)
		doc.approver = MANAGER_USER  # legitimate by HRMS's rule, but his own request
		with self.assertRaisesRegex(frappe.ValidationError, f"^{SELF_ROUTING}$"):
			doc.save()
		frappe.set_user("Administrator")
		frappe.db.delete("Department Approver", {"parent": dept, "approver": OTHER})
		self.assertIsNone(approvers.default_shift_approver(manager))
		frappe.set_user(MANAGER_USER)
		with self.assertRaisesRegex(frappe.ValidationError, f"^{NO_SHIFT_APPROVER}$"):
			shift.request_create(EVENING_SHIFT, day, day)

	def test_reroute_moves_self_routed_and_never_to_the_applicant(self):
		manager = self.seed["manager"]
		dept = self._department("Reroute", "expense_approvers", [MANAGER_USER, OTHER])
		frappe.db.set_value("Employee", manager, {"department": dept, "expense_approver": None})
		name = self._claim(MANAGER_USER, manager)
		frappe.db.set_value(DOCTYPE, name, "expense_approver", MANAGER_USER)  # self-routed (legacy)
		self.assertEqual(approvers.reroute_open_claims([manager])["moved"], [name])
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "expense_approver"), OTHER)
		# HR drops khalid: the claim has nowhere to go but salim himself, so it stays (and the audit
		# lists it).
		doc = frappe.get_doc("Department", dept)
		doc.expense_approvers = [r for r in doc.expense_approvers if r.approver != OTHER]
		doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "expense_approver"), OTHER)
		rows = {r["name"]: r for r in approvers.audit_expense_routing()}
		self.assertIs(rows[name]["misrouted"], True)

	def test_audits_list_self_routed(self):
		manager = self.seed["manager"]
		frappe.db.set_value(
			"Employee",
			manager,
			{"expense_approver": HR_USER, "leave_approver": HR_USER, "shift_request_approver": HR_USER},
		)
		claim = self._claim(MANAGER_USER, manager)
		monday = _free_week(self.seed)
		frappe.set_user(MANAGER_USER)
		leave_app = leave.apply(LWP, str(monday), str(monday))["name"]
		shift_request = shift.request_create(EVENING_SHIFT, str(monday), str(monday))["name"]
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Employee",
			manager,
			{
				"expense_approver": MANAGER_USER,
				"leave_approver": MANAGER_USER,
				"shift_request_approver": MANAGER_USER,
			},
		)
		frappe.db.set_value(DOCTYPE, claim, "expense_approver", MANAGER_USER)
		frappe.db.set_value("Leave Application", leave_app, "leave_approver", MANAGER_USER)
		frappe.db.set_value("Shift Request", shift_request, "approver", MANAGER_USER)
		for audit, name in (
			(approvers.audit_expense_routing, claim),
			(approvers.audit_leave_routing, leave_app),
			(approvers.audit_shift_routing, shift_request),
		):
			with self.subTest(audit.__name__):
				rows = {r["name"]: r for r in audit()}
				self.assertIn(name, rows)
				self.assertIs(rows[name]["self_routed"], True)
				self.assertIs(rows[name]["misrouted"], False)

	# --- I3: payslip access audit

	def test_audit_payslip_access(self):
		self.assertIn(payslip_access.audit_payslip_access, frappe.whitelisted)
		for user in (EMPLOYEE_USER, HR_USER):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				payslip_access.audit_payslip_access()
		frappe.set_user("Administrator")
		admin_roles = [
			r.role for r in frappe.get_single("HR App Settings").get(payslip_access.PAYSLIP_ADMIN_FIELD)
		]
		before = {r["role"] for r in payslip_access.audit_payslip_access()}
		self.assertNotIn("Employee", before)
		self.assertFalse(before & {"HR User", "HR Manager"})
		if not frappe.db.exists("Role", PAYROLL_ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": PAYROLL_ROLE, "desk_access": 1}).insert()
		frappe.get_doc("User", ACCOUNTANT).add_roles(PAYROLL_ROLE)
		frappe.permissions.add_permission("Payroll Entry", PAYROLL_ROLE)
		try:
			for ptype in ("create", "submit"):
				frappe.permissions.update_permission_property("Payroll Entry", PAYROLL_ROLE, 0, ptype, 1)
			rows = {r["role"]: r for r in payslip_access.audit_payslip_access()}
			row = rows[PAYROLL_ROLE]
			self.assertEqual(row["permissions"], {"Payroll Entry": ["create", "submit"]})
			self.assertEqual(row["users"], [ACCOUNTANT])
			self.assertIn("may run payroll", row["reason"])
			set_payslip_admin_roles([*admin_roles, PAYROLL_ROLE])
			self.assertNotIn(PAYROLL_ROLE, {r["role"] for r in payslip_access.audit_payslip_access()})
		finally:
			frappe.set_user("Administrator")
			set_payslip_admin_roles(admin_roles)
			frappe.db.delete("Custom DocPerm", {"parent": "Payroll Entry"})
			frappe.clear_cache(doctype="Payroll Entry")
			frappe.get_doc("User", ACCOUNTANT).remove_roles(PAYROLL_ROLE)
			frappe.delete_doc("Role", PAYROLL_ROLE, force=1, ignore_permissions=True)

	# --- I5: the slip's rounding, as stored (HRMS's payroll bank entry pays net_pay, unrounded)

	def test_rounded_slip_reports_net_pay_rounded_total_and_rounding(self):
		fatma = self.seed["employee"]
		slip = frappe.get_all(
			"Salary Slip", {"employee": fatma, "docstatus": 1}, ["name", "net_pay", "rounded_total"], limit=1
		)[0]
		try:
			frappe.db.set_value(
				"Salary Slip", slip.name, {"net_pay": 944.425, "rounded_total": 944}, update_modified=False
			)
			frappe.db.set_single_value("Payroll Settings", "disable_rounded_total", 0)
			frappe.set_user(EMPLOYEE_USER)
			detail = payslip.get(slip.name)
			# 944.425 at the slip currency's precision (3 for OMR where the number format says so).
			net = flt(944.425, detail["precision"])
			self.assertNotIn("paid_net", detail)
			self.assertEqual(
				(detail["net_pay"], detail["rounded_total"], detail["rounding_disabled"]), (net, 944.0, False)
			)
			year = int(detail["start_date"][:4])
			row = {s["name"]: s for s in payslip.list(year=year)["slips"]}[slip.name]
			self.assertNotIn("paid_net", row)
			self.assertEqual(
				(row["net_pay"], row["rounded_total"], row["rounding_disabled"]), (net, 944.0, False)
			)
			frappe.set_user("Administrator")
			frappe.db.set_single_value("Payroll Settings", "disable_rounded_total", 1)
			frappe.set_user(EMPLOYEE_USER)
			self.assertIs(payslip.get(slip.name)["rounding_disabled"], True)
			row = {s["name"]: s for s in payslip.list(year=year)["slips"]}[slip.name]
			self.assertIs(row["rounding_disabled"], True)
			self.assertEqual(row["net_pay"], net)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value(
				"Salary Slip",
				slip.name,
				{"net_pay": slip.net_pay, "rounded_total": slip.rounded_total},
				update_modified=False,
			)

	# --- M3: receipts are what the app stored

	def test_other_attachments_are_not_receipts(self):
		name = self._claim()
		lookalike = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "receipt-7.png",  # named like one, but not an image
				"attached_to_doctype": DOCTYPE,
				"attached_to_name": name,
				"is_private": 1,
				"content": b"not an image",
			}
		).insert(ignore_permissions=True)
		link = frappe.get_doc(
			{
				"doctype": "File",
				"file_url": "https://example.com/receipt-8.jpg",
				"file_name": "receipt-8.jpg",
				"attached_to_doctype": DOCTYPE,
				"attached_to_name": name,
			}
		).insert(ignore_permissions=True)
		scan = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "notes.txt",
				"attached_to_doctype": DOCTYPE,
				"attached_to_name": name,
				"is_private": 1,
				"content": b"a note from the desk",
			}
		).insert(ignore_permissions=True)
		frappe.set_user(EMPLOYEE_USER)
		listed = [r["file"] for r in requests.get("expense", name)["receipts"]]
		self.assertEqual(len(listed), 2)  # the app's receipt, and the look-alike (served as 403)
		self.assertNotIn(link.name, listed)
		self.assertNotIn(scan.name, listed)
		for file in (lookalike.name, link.name, scan.name):
			with (
				self.subTest(file=file),
				self.assertRaisesRegex(frappe.PermissionError, f"^{RECEIPT_DENIED}$"),
			):
				expense.receipt(name, file)
		own = next(f for f in listed if f != lookalike.name)
		expense.receipt(name, own)
		self.assertEqual(frappe.local.response.content_type, "image/png")
		# A receipt whose disk file is gone: 403, not a 500.
		frappe.set_user("Administrator")
		path = frappe.get_doc("File", own).get_full_path()
		os.remove(path)
		frappe.set_user(EMPLOYEE_USER)
		frappe.local.response = frappe._dict()
		with self.assertRaisesRegex(frappe.PermissionError, f"^{RECEIPT_DENIED}$"):
			expense.receipt(name, own)

	# --- M2: advance totals per currency

	def test_advance_totals_per_currency(self):
		rows = [
			frappe._dict(currency="OMR", balance_amount=10),
			frappe._dict(currency="USD", balance_amount=5),
			frappe._dict(currency="OMR", balance_amount=2.5),
		]
		totals = advance_totals(rows, "OMR")
		self.assertEqual([(t["currency"], t["total"]) for t in totals], [("OMR", 12.5), ("USD", 5.0)])
		self.assertEqual(advance_totals([], "OMR"), [])
		company_currency = frappe.get_cached_value("Company", COMPANY, "default_currency")
		other = "USD" if company_currency != "USD" else "EUR"
		outstanding = [
			frappe._dict(
				name="HR-EAD-1",
				purpose="Fuel",
				posting_date=nowdate(),
				currency=company_currency,
				advance_amount=10,
				paid_amount=10,
				balance_amount=10,
				status="Paid",
			),
			frappe._dict(
				name="HR-EAD-2",
				purpose="Trip",
				posting_date=nowdate(),
				currency=other,
				advance_amount=100,
				paid_amount=100,
				balance_amount=100,
				status="Paid",
			),
		]
		frappe.set_user(EMPLOYEE_USER)
		with patch("future.mobile.api.v1.advance.outstanding_advances", return_value=outstanding):
			result = advance.balance()
		self.assertEqual(result["total"], 10)  # never 110
		self.assertEqual(
			[(t["currency"], t["total"]) for t in result["totals"]], [(company_currency, 10), (other, 100)]
		)
		self.assertEqual([a["currency"] for a in result["advances"]], [company_currency, other])
