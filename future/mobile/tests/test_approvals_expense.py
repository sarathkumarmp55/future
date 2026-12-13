"""Expense claim approvals (Plan 4 Task 5): the routed queue (PD3), the atomic, full decision that
posts the claim to the ledger (PD6), no self-decision (PD5), the decided-claim freeze, the
approver's advance context, and a Workflow site.

fatma files Travel 12.500 + Food 4.200 with one receipt; salim (her expense approver) or huda (HR
User) decide."""

from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_datetime
from hrms.hr.doctype.pwa_notification.pwa_notification import PWANotification

from future.mobile.api.v1 import advance, approvals, bootstrap, expense, requests
from future.mobile.kinds import get_kind
from future.mobile.tests.payments import clean_payment_entries, pay
from future.mobile.tests.seed import (
	ABBR,
	COMPANY,
	EMPLOYEE_USER,
	EXPENSE_PAYABLE_ACCOUNT,
	HR_USER,
	MANAGER_USER,
	run,
)
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_expense import fixture, item
from future.mobile.tests.test_expense_routing import clean_claims

DOCTYPE = "Expense Claim"
TEMP_APPROVER = "rashid.t5@alnoor.test"  # holds Expense Approver, approves nobody's claims
OWN = "You cannot decide your own request."
NOT_APPROVER = "You are not the approver for this request."
REASON_REQUIRED = "Please give a reason for rejecting."
NOT_OPEN = "This request is no longer open."
FROZEN = "This claim has been decided. Its expenses and amounts can no longer be changed."
FROZEN_AR = "تم البت في هذه المطالبة. لا يمكن تغيير مصروفاتها ومبالغها بعد الآن."
RECEIPT_DENIED = "You cannot view this receipt."
SELF_APPROVAL_SETTING = "prevent_self_expense_approval"
EMPLOYEE_FIELDS = ("expense_approver", "department")
SEED_USERS = (EMPLOYEE_USER, MANAGER_USER, HR_USER)
QUEUE_KEYS = {
	"name",
	"kind",
	"title",
	"employee_name",
	"from_date",
	"to_date",
	"days",
	"posting_date",
	"reason",
	"amount",
	"currency",
	"precision",
	"item_count",
}
WORKFLOW = "hr_api Test Expense Workflow"
PAYABLE_FIELD = "default_expense_claim_payable_account"
POSTING = "hrms.hr.doctype.expense_claim.expense_claim.make_gl_entries"
UNAVAILABLE = "Expense claims are not set up for your company yet. Contact HR."
CHANGED = "This request has changed. Please review it again."
CHANGED_AR = "تغيّر هذا الطلب. يرجى مراجعته مرة أخرى."
ACCOUNTANT = "nasser.t5@alnoor.test"  # Accounts User, nobody's approver


def clean_journal_entries(doctype, names) -> None:
	"""The Journal/Payment Entries that paid these advances or claims, with their ledger rows."""
	clean_payment_entries(doctype, names)
	entries = frappe.get_all(
		"Journal Entry Account",
		filters={"reference_type": doctype, "reference_name": ("in", names or [""])},
		pluck="parent",
		distinct=True,
	)
	for je in entries:
		if frappe.db.get_value("Journal Entry", je, "docstatus") == 1:
			frappe.get_doc("Journal Entry", je).cancel()
	for je in entries:
		frappe.delete_doc("Journal Entry", je, force=1, ignore_permissions=True)
		for ledger in ("GL Entry", "Payment Ledger Entry", "Advance Payment Ledger Entry"):
			frappe.db.delete(ledger, {"voucher_no": je})


def clean_advances(employees) -> None:
	"""The employees' advances' Journal Entries and ledger rows (clean_claims removes the advances)."""
	names = frappe.get_all("Employee Advance", {"employee": ("in", employees)}, pluck="name")
	clean_journal_entries("Employee Advance", names)
	for name in names:
		frappe.db.delete("Advance Payment Ledger Entry", {"against_voucher_no": name})


class ExpenseApprovalTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		_ensure_user(TEMP_APPROVER, "Rashid", ["Employee", "Expense Approver"])
		_ensure_user(ACCOUNTANT, "Nasser", ["Employee", "Accounts User"])
		cls.employees = [cls.seed["employee"], cls.seed["manager"], cls.seed["hr_employee"]]
		cls.original = {
			e: frappe.db.get_value("Employee", e, EMPLOYEE_FIELDS, as_dict=True) for e in cls.employees
		}
		cls.roles = {user: set(frappe.get_roles(user)) for user in SEED_USERS}
		cls.self_approval = frappe.db.get_single_value("HR Settings", SELF_APPROVAL_SETTING)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for user in (TEMP_APPROVER, ACCOUNTANT):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.local.response = frappe._dict()
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		self._clean()
		for employee, values in self.original.items():
			frappe.db.set_value("Employee", employee, dict(values))
		for user, roles in self.roles.items():
			added = set(frappe.get_roles(user)) - roles
			if added:
				frappe.get_doc("User", user).remove_roles(*added)
		frappe.db.set_single_value("HR Settings", SELF_APPROVAL_SETTING, self.self_approval)
		frappe.local.response = frappe._dict()

	def _clean(self):
		"""The claims (cancelled, then deleted, with their GL, notifications, comments, versions),
		their receipts, and the advances with the entries that paid them."""
		names = frappe.get_all(DOCTYPE, {"employee": ("in", self.employees)}, pluck="name")
		clean_journal_entries(DOCTYPE, names)
		clean_advances(self.employees)
		clean_claims(self.employees)
		for name in names:
			for f in frappe.get_all(
				"File", {"attached_to_doctype": DOCTYPE, "attached_to_name": name}, pluck="name"
			):
				frappe.delete_doc("File", f, force=1, ignore_permissions=True)
			frappe.db.delete("Deleted Document", {"deleted_doctype": DOCTYPE, "deleted_name": name})

	def _claim(self, user=EMPLOYEE_USER, employee=None) -> str:
		"""Travel 12.500 + Food 4.200 with one receipt, filed through the app's own create."""
		frappe.set_user(user)
		name = expense._create(
			employee or self.seed["employee"],
			[item(), item("Food", "4.200", description="Lunch")],
			"Client visit",
			"",
			[fixture("receipt.png")],
		)["name"]
		frappe.set_user("Administrator")
		return name

	def _self_routed_claim(self, user, employee, via=HR_USER) -> str:
		"""A claim of `employee` routed to their own `user`, as one filed before hr_api stopped routing
		claims to their applicant (Plan 4 I2) or routed so in the desk by HR: filed while `via`
		approves for them, then the routing (Employee and claim) moved to `user`."""
		frappe.db.set_value("Employee", employee, "expense_approver", via)
		name = self._claim(user, employee)
		frappe.db.set_value("Employee", employee, "expense_approver", user)
		frappe.db.set_value(DOCTYPE, name, "expense_approver", user)
		return name

	def _row(self, name):
		return frappe.db.get_value(
			DOCTYPE,
			name,
			["docstatus", "approval_status", "status", "total_sanctioned_amount"],
			as_dict=True,
		)

	def _gl(self, name) -> list[tuple]:
		return sorted(
			(r.account, r.debit, r.credit, r.party or None)
			for r in frappe.get_all(
				"GL Entry",
				{"voucher_type": DOCTYPE, "voucher_no": name, "is_cancelled": 0},
				["account", "debit", "credit", "party"],
			)
		)

	def _notifications(self, name, to_user=EMPLOYEE_USER) -> list[str]:
		return frappe.get_all(
			"PWA Notification",
			{"reference_document_type": DOCTYPE, "reference_document_name": name, "to_user": to_user},
			pluck="message",
			order_by="creation asc",
		)

	def _versions(self, name) -> int:
		return frappe.db.count("Version", {"ref_doctype": DOCTYPE, "docname": name})

	def _timeline(self, name, user=EMPLOYEE_USER) -> list[str]:
		frappe.set_user(user)
		return [e["action"] for e in requests.get("expense", name)["timeline"]]

	def _approved_message(self, name, by="Salim Al-Harthy", status="Approved") -> str:
		return (
			f"<strong>Your</strong> <strong>Expense Claim</strong> {name} has been "
			f"<strong>{status}</strong> by <strong>{by}</strong>"
		)


class TestExpenseApprovals(ExpenseApprovalTestCase):
	def test_counts_and_bootstrap(self):
		name = self._claim()
		frappe.set_user(MANAGER_USER)
		counts = approvals.counts()
		self.assertEqual(counts["expense"], 1)
		self.assertEqual(list(counts), ["leave", "shift", "expense"])  # KINDS order
		data = bootstrap.get()
		self.assertEqual(data["approvals_counts"]["expense"], 1)
		self.assertEqual(data["approvals_total"], sum(data["approvals_counts"].values()))
		# Plan 2's fields keep their leave-only meaning.
		self.assertEqual(
			(data["approvals_count"], data["is_approver"]), (data["approvals_counts"]["leave"], True)
		)

		rows = approvals.list(kind="expense")
		self.assertEqual([r["name"] for r in rows], [name])
		self.assertEqual(set(rows[0]), QUEUE_KEYS)
		precision = rows[0]["precision"]
		self.assertEqual(
			{k: v for k, v in rows[0].items() if k not in ("name", "from_date", "posting_date", "precision")},
			{
				"kind": "expense",
				"title": "Travel",
				"employee_name": "Fatma Al-Balushi",
				"to_date": None,
				"days": None,
				"reason": "Client visit",
				"amount": 16.7,
				"currency": "OMR",
				"item_count": 2,
			},
		)
		self.assertIn(precision, (2, 3))  # site-dependent (get_field_precision)

		frappe.set_user(EMPLOYEE_USER)
		self.assertNotIn("expense", approvals.counts())
		self.assertNotIn("expense", bootstrap.get()["approvals_counts"])
		frappe.set_user(HR_USER)  # HR decides any claim, but none is routed to huda
		self.assertNotIn("expense", approvals.counts())

	def test_queue_reads_titles_in_one_query(self):
		"""No N+1: the queue's titles and item counts come from one Expense Claim Detail query."""
		self._claim()
		self._claim()
		frappe.set_user(MANAGER_USER)
		queries = []
		real_sql = frappe.db.sql

		def spy(query, *args, **kwargs):
			queries.append(str(query))
			return real_sql(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", spy):
			rows = approvals.list(kind="expense")
		self.assertEqual(len(rows), 2)
		self.assertEqual(len([q for q in queries if "tabExpense Claim Detail" in q]), 1)

	def test_bootstrap_asks_each_approver_lookup_once(self):
		"""The expense segment and is_approver share their lookups (bootstrap's query bound for a
		plain employee is unchanged: has_queue asks nothing without the Expense Approver role)."""
		frappe.set_user(MANAGER_USER)
		bootstrap.get()
		queries = []
		real_sql = frappe.db.sql

		def spy(query, *args, **kwargs):
			queries.append(str(query))
			return real_sql(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", spy):
			bootstrap.get()
		self.assertLessEqual(len([q for q in queries if "tabDepartment Approver" in q]), 1)
		self.assertEqual(len([q for q in queries if "`expense_approver`" in q and "tabEmployee" in q]), 1)

	def test_get_carries_items_receipts_and_actions(self):
		name = self._claim()
		frappe.set_user(MANAGER_USER)
		detail = approvals.get("expense", name)
		self.assertEqual(
			[(i["expense_type"], i["amount"]) for i in detail["items"]], [("Travel", 12.5), ("Food", 4.2)]
		)
		self.assertEqual([r["file_name"] for r in detail["receipts"]], ["receipt-1.png"])
		self.assertEqual(detail["actions"], ["approve", "reject"])
		self.assertEqual(
			detail["action_details"][1], {"action": "reject", "label": "Reject", "is_rejection": True}
		)
		self.assertEqual((detail["advance_balance"], detail["currency"]), (0.0, "OMR"))
		# The approver opens the receipt.
		expense.receipt(name, detail["receipts"][0]["file"])
		self.assertEqual(frappe.local.response.content_type, "image/png")

	def test_approve_posts_gl(self):
		name = self._claim()
		frappe.set_user(MANAGER_USER)
		with patch.object(PWANotification, "send_push_notification") as push:
			self.assertEqual(
				approvals.act("expense", name, "approve"),
				{"name": name, "status": "Approved", "docstatus": 1},
			)
		push.assert_called_once()
		frappe.set_user("Administrator")
		row = self._row(name)
		self.assertEqual((row.docstatus, row.approval_status, row.status), (1, "Approved", "Unpaid"))
		self.assertEqual(row.total_sanctioned_amount, 16.7)
		self.assertEqual(
			self._gl(name),
			sorted(
				[
					(EXPENSE_PAYABLE_ACCOUNT, 0.0, 16.7, self.seed["employee"]),
					(f"Travel Expenses - {ABBR}", 12.5, 0.0, None),
					(f"Entertainment Expenses - {ABBR}", 4.2, 0.0, None),
				]
			),
		)
		self.assertEqual(self._notifications(name), [self._approved_message(name)])
		frappe.set_user(EMPLOYEE_USER)
		detail = requests.get("expense", name)
		self.assertEqual((detail["status"], detail["payment_status"]), ("Approved", "Unpaid"))
		self.assertEqual(self._timeline(name), ["Request created", "Request approved"])
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.counts()["expense"], 0)
		with self.assertRaisesRegex(frappe.ValidationError, NOT_OPEN):
			approvals.act("expense", name, "approve")

	def test_approve_sanctions_full_amounts(self):
		"""PD6: an approval sanctions every row in full (a partial sanction set in the desk is
		undone), through the decided-claim freeze, which admits the approver's own decision."""
		name = self._claim()
		doc = frappe.get_doc(DOCTYPE, name)
		doc.expenses[0].sanctioned_amount = 10
		doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "total_sanctioned_amount"), 14.2)
		frappe.set_user(MANAGER_USER)
		approvals.act("expense", name, "approve", reason="Fine")
		frappe.set_user("Administrator")
		self.assertEqual(self._row(name).total_sanctioned_amount, 16.7)
		self.assertIn((f"Travel Expenses - {ABBR}", 12.5, 0.0, None), self._gl(name))
		self.assertEqual(self._timeline(name)[-1], "Fine")  # an approval's reason, as Info

	def test_reject_requires_reason(self):
		name = self._claim()
		frappe.set_user(MANAGER_USER)
		with self.assertRaisesRegex(frappe.ValidationError, REASON_REQUIRED):
			approvals.act("expense", name, "reject")
		with self.assertRaisesRegex(frappe.ValidationError, REASON_REQUIRED):
			approvals.act("expense", name, "reject", reason="   ")
		row = self._row(name)
		self.assertEqual((row.docstatus, row.approval_status), (0, "Draft"))

	def test_reject(self):
		name = self._claim()
		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			approvals.act("expense", name, "reject", reason="No receipt for the taxi"),
			{"name": name, "status": "Rejected", "docstatus": 1},
		)
		frappe.set_user("Administrator")
		row = self._row(name)
		self.assertEqual(
			(row.docstatus, row.approval_status, row.status, row.total_sanctioned_amount),
			(1, "Rejected", "Rejected", 0),
		)
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": name}))
		self.assertEqual(
			self._timeline(name), ["Request created", "Request rejected", "No receipt for the taxi"]
		)
		frappe.set_user("Administrator")
		self.assertEqual(self._notifications(name), [self._approved_message(name, status="Rejected")])
		frappe.set_user(EMPLOYEE_USER)
		self.assertIsNone(requests.get("expense", name)["payment_status"])

	def test_refusal_rolls_back(self):
		"""PD6: ERPNext refuses the posting; nothing of the decision remains (no Version, comment,
		notification, realtime event), and the claim can be decided once the cause is gone."""
		name = self._claim()
		versions = self._versions(name)
		comments = frappe.db.count("Comment", {"reference_doctype": DOCTYPE, "reference_name": name})
		realtime = len(getattr(frappe.local, "_realtime_log", ()))
		frappe.set_user(MANAGER_USER)
		with (
			patch.object(PWANotification, "send_push_notification") as push,
			patch(POSTING, side_effect=frappe.ValidationError("Posting refused")),
		):
			with self.assertRaisesRegex(frappe.ValidationError, "Posting refused"):
				approvals.act("expense", name, "approve", reason="Fine by me")
		push.assert_not_called()
		frappe.set_user("Administrator")
		row = self._row(name)
		self.assertEqual((row.docstatus, row.approval_status), (0, "Draft"))
		self.assertEqual(self._versions(name), versions)
		self.assertEqual(
			frappe.db.count("Comment", {"reference_doctype": DOCTYPE, "reference_name": name}), comments
		)
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": name}))
		self.assertEqual(self._notifications(name), [])
		self.assertEqual(len(getattr(frappe.local, "_realtime_log", ())), realtime)

		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.act("expense", name, "approve")["status"], "Approved")
		frappe.set_user("Administrator")
		self.assertEqual(len(self._notifications(name)), 1)

	def test_no_payable_account_refused_before_anything(self):
		"""PD8 at decision time: neither the claim nor the Company has a payable account; approve
		and reject both get the plain sentence, and nothing is written."""
		name = self._claim()
		frappe.db.set_value("Company", COMPANY, PAYABLE_FIELD, None)
		self.addCleanup(frappe.db.set_value, "Company", COMPANY, PAYABLE_FIELD, EXPENSE_PAYABLE_ACCOUNT)
		frappe.get_doc(DOCTYPE, name).db_set("payable_account", None)
		versions = self._versions(name)
		frappe.set_user(MANAGER_USER)
		for decision, reason in (("approve", ""), ("reject", "No")):
			with self.subTest(decision), self.assertRaisesRegex(frappe.ValidationError, UNAVAILABLE):
				approvals.act("expense", name, decision, reason=reason)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "لم يتم إعداد مطالبات المصروفات"):
			approvals.act("expense", name, "approve")
		frappe.local.lang = "en"
		frappe.set_user("Administrator")
		row = self._row(name)
		self.assertEqual((row.docstatus, row.approval_status), (0, "Draft"))
		self.assertEqual(self._versions(name), versions)
		# The Company default alone is enough: the decision's save fetches it into the claim.
		frappe.db.set_value("Company", COMPANY, PAYABLE_FIELD, EXPENSE_PAYABLE_ACCOUNT)
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.act("expense", name, "approve")["status"], "Approved")

	def test_paying_an_approved_claim_reaches_paid(self):
		"""Regression: the decided-claim guard leaves HRMS's payment flow alone."""
		name = self._claim()
		frappe.set_user(MANAGER_USER)
		approvals.act("expense", name, "approve")
		frappe.set_user("Administrator")
		pay(DOCTYPE, name, "HR-API-T5")
		self.assertEqual(self._row(name).status, "Paid")
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(requests.get("expense", name)["payment_status"], "Paid")

	# --- stale view (expected_modified)

	def test_stale_view_refused(self):
		name = self._claim()
		frappe.set_user(MANAGER_USER)
		seen = approvals.get("expense", name)["modified"]
		frappe.set_user("Administrator")
		self.assertEqual(
			seen, frappe.db.get_value(DOCTYPE, name, "modified").strftime("%Y-%m-%d %H:%M:%S.%f")
		)
		# fatma raises an amount while salim looks at the claim.
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.expenses[0].amount = 50
		doc.expenses[0].sanctioned_amount = 50
		doc.save()
		frappe.set_user(MANAGER_USER)
		# Without microseconds and a second earlier: never the stored value, whatever its fraction.
		earlier = (get_datetime(seen) - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
		for expected in (seen, "not a date", earlier):
			with self.subTest(expected), self.assertRaisesRegex(frappe.ValidationError, CHANGED):
				approvals.act("expense", name, "approve", expected_modified=expected)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, CHANGED_AR):
			approvals.act("expense", name, "approve", expected_modified=seen)
		frappe.local.lang = "en"
		self.assertEqual(self._row(name).docstatus, 0)
		fresh = approvals.get("expense", name)["modified"]
		self.assertEqual(
			approvals.act("expense", name, "approve", expected_modified=fresh)["status"], "Approved"
		)
		frappe.set_user("Administrator")
		self.assertEqual(self._row(name).total_sanctioned_amount, 54.2)

	def test_unchanged_view_and_old_builds_pass(self):
		first, second = self._claim(), self._claim()
		frappe.set_user(MANAGER_USER)
		approvals.get("expense", first)
		frappe.set_user("Administrator")
		stored = str(frappe.db.get_value(DOCTYPE, first, "modified"))  # frappe's own string form
		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			approvals.act("expense", first, "approve", expected_modified=stored)["status"],
			"Approved",
		)
		self.assertEqual(approvals.act("expense", second, "approve")["status"], "Approved")  # absent

	def test_unrouted_approver_refused(self):
		name = self._claim()
		file = frappe.get_all("File", {"attached_to_name": name}, pluck="name")[0]
		frappe.set_user(TEMP_APPROVER)  # frappe alone lets any Expense Approver read and submit
		self.assertNotIn("expense", approvals.counts())
		self.assertEqual(approvals.list(kind="expense"), [])
		with self.assertRaisesRegex(frappe.PermissionError, NOT_APPROVER):
			approvals.get("expense", name)
		with self.assertRaisesRegex(frappe.PermissionError, NOT_APPROVER):
			approvals.act("expense", name, "approve")
		with self.assertRaisesRegex(frappe.PermissionError, RECEIPT_DENIED):
			expense.receipt(name, file)
		# Routed to him behind HRMS's back (a direct database write): routing alone is not trusted.
		frappe.set_user("Administrator")
		frappe.db.set_value(DOCTYPE, name, "expense_approver", TEMP_APPROVER)
		frappe.set_user(TEMP_APPROVER)
		self.assertEqual(approvals.list(kind="expense"), [])
		with self.assertRaises(frappe.PermissionError):
			approvals.act("expense", name, "approve")
		frappe.set_user(MANAGER_USER)  # nor is salim the approver of a claim misrouted away
		with self.assertRaises(frappe.PermissionError):
			approvals.get("expense", name)
		frappe.set_user("Administrator")
		self.assertEqual(self._row(name).docstatus, 0)

	def test_hr_can_decide_any(self):
		name = self._claim()
		frappe.set_user(HR_USER)
		self.assertEqual(approvals.list(kind="expense"), [])  # not routed to huda
		self.assertEqual(approvals.get("expense", name)["actions"], ["approve", "reject"])
		self.assertEqual(approvals.act("expense", name, "approve")["status"], "Approved")
		frappe.set_user("Administrator")
		self.assertEqual(self._row(name).status, "Unpaid")
		self.assertEqual(self._notifications(name), [self._approved_message(name, by="Huda Al-Rawahi")])

	def test_self_decision_blocked(self):
		"""PD5: salim's own claim, routed to himself, with HRMS's own check off."""
		frappe.db.set_single_value("HR Settings", SELF_APPROVAL_SETTING, 0)
		name = self._self_routed_claim(MANAGER_USER, self.seed["manager"])
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "expense_approver"), MANAGER_USER)
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.list(kind="expense"), [])
		self.assertEqual(approvals.counts()["expense"], 0)
		self.assertEqual(approvals.get("expense", name)["actions"], [])
		for decision, reason in (("approve", ""), ("reject", "Mine")):
			with self.subTest(decision), self.assertRaisesRegex(frappe.PermissionError, OWN):
				approvals.act("expense", name, decision, reason=reason)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.PermissionError, "لا يمكنك البت في طلبك."):
			approvals.act("expense", name, "approve")
		frappe.local.lang = "en"
		# HR is held to it too.
		frappe.set_user("Administrator")
		his = self._self_routed_claim(HR_USER, self.seed["hr_employee"], via=MANAGER_USER)
		frappe.set_user(HR_USER)
		with self.assertRaisesRegex(frappe.PermissionError, OWN):
			approvals.act("expense", his, "approve")
		frappe.set_user("Administrator")
		self.assertEqual((self._row(name).docstatus, self._row(his).docstatus), (0, 0))

	def test_context_advance_balance(self):
		frappe.set_user(EMPLOYEE_USER)
		paid = advance.create("Client visit", "50.000")["name"]
		advance.create("Not paid yet", "20.000")
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Employee Advance", paid)
		doc.submit()
		pay("Employee Advance", paid, "HR-API-T5")
		name = self._claim()
		frappe.set_user(MANAGER_USER)
		detail = approvals.get("expense", name)
		self.assertEqual((detail["advance_balance"], detail["currency"]), (50.0, "OMR"))
		frappe.set_user(EMPLOYEE_USER)  # the employee's own balance reads the same rows
		self.assertEqual(advance.balance()["total"], 50.0)

	# --- the decided-claim freeze (carried from Task 2)

	def _desk_approved(self) -> str:
		"""A claim salim marked Approved in the desk without submitting it."""
		name = self._claim()
		frappe.set_user(MANAGER_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.approval_status = "Approved"
		doc.flags.ignore_permissions = True
		doc.save()
		frappe.set_user("Administrator")
		return name

	def test_employee_cannot_change_a_decided_claim(self):
		name = self._desk_approved()
		changes = {
			"a higher amount": lambda d: setattr(d.expenses[0], "amount", 99),
			"another type": lambda d: setattr(d.expenses[1], "expense_type", "Travel"),
			"another date": lambda d: setattr(
				d.expenses[0], "expense_date", frappe.utils.add_days(d.expenses[0].expense_date, -1)
			),
			"a row added": lambda d: d.append("expenses", item("Food", 1)),
			"a row removed": lambda d: d.expenses.pop(),
		}
		for label, change in changes.items():
			with self.subTest(label):
				frappe.set_user(EMPLOYEE_USER)
				doc = frappe.get_doc(DOCTYPE, name)
				change(doc)
				with self.assertRaisesRegex(frappe.ValidationError, FROZEN):
					doc.save()
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "total_claimed_amount"), 16.7)
		# What is not about money still saves.
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.expenses[0].description = "Taxi to the airport"
		doc.save()
		frappe.local.lang = "ar"
		doc = frappe.get_doc(DOCTYPE, name)
		doc.expenses[0].amount = 99
		with self.assertRaisesRegex(frappe.ValidationError, FROZEN_AR):
			doc.save()

	def test_open_claim_stays_editable(self):
		name = self._claim()
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.expenses[0].amount = 13
		doc.expenses[0].sanctioned_amount = 13
		doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "total_claimed_amount"), 17.2)

	def test_approver_and_hr_may_adjust_a_decided_claim(self):
		name = self._desk_approved()
		for user in (MANAGER_USER, HR_USER):
			with self.subTest(user):
				frappe.set_user(user)
				doc = frappe.get_doc(DOCTYPE, name)
				doc.expenses[0].sanctioned_amount = 10 if user == MANAGER_USER else 11
				doc.flags.ignore_permissions = True
				doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "total_sanctioned_amount"), 15.2)
		frappe.set_user(TEMP_APPROVER)  # an Expense Approver who is not hers is not
		doc = frappe.get_doc(DOCTYPE, name)
		doc.expenses[0].sanctioned_amount = 1
		doc.flags.ignore_permissions = True
		with self.assertRaisesRegex(frappe.ValidationError, FROZEN):
			doc.save()

	def test_approver_cannot_change_claimed_amounts(self):
		"""The approver's exemption is the sanction only: never the employee's claimed amounts, the
		rows themselves, or where they book."""
		name = self._desk_approved()
		changes = {
			"claimed amount": lambda d: setattr(d.expenses[0], "amount", 20),
			"claimed amount down with its sanction": lambda d: (
				setattr(d.expenses[0], "amount", 10),
				setattr(d.expenses[0], "sanctioned_amount", 10),
			),
			"a row removed": lambda d: d.expenses.pop(),
			"expense account": lambda d: setattr(
				d.expenses[0], "default_account", f"Entertainment Expenses - {ABBR}"
			),
		}
		for label, change in changes.items():
			with self.subTest(label):
				frappe.set_user(MANAGER_USER)
				doc = frappe.get_doc(DOCTYPE, name)
				change(doc)
				doc.flags.ignore_permissions = True
				with self.assertRaisesRegex(frappe.ValidationError, FROZEN):
					doc.save()

	def test_finance_may_correct_accounts_only(self):
		name = self._desk_approved()
		frappe.set_user(ACCOUNTANT)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.expenses[0].default_account = f"Entertainment Expenses - {ABBR}"
		doc.flags.ignore_permissions = True
		doc.save()
		self.assertEqual(
			frappe.db.get_value("Expense Claim Detail", doc.expenses[0].name, "default_account"),
			f"Entertainment Expenses - {ABBR}",
		)
		for label, change in {
			"sanctioned amount": lambda d: setattr(d.expenses[0], "sanctioned_amount", 1),
			"claimed amount": lambda d: setattr(d.expenses[0], "amount", 20),
		}.items():
			with self.subTest(label):
				doc = frappe.get_doc(DOCTYPE, name)
				change(doc)
				doc.flags.ignore_permissions = True
				with self.assertRaisesRegex(frappe.ValidationError, FROZEN):
					doc.save()

	def test_hooks_and_messages(self):
		events = frappe.get_hooks("doc_events")[DOCTYPE]
		self.assertIn("future.mobile.utils.approvers.guard_decided_claim_items", events["validate"])
		frappe.local.lang = "ar"
		self.assertEqual(
			frappe._("Approval Status must be 'Approved' or 'Rejected'"),
			"يجب أن تكون حالة الموافقة «معتمد» أو «مرفوض»",
		)
		self.assertEqual(
			frappe._("Row {0}: {1} is required in the expenses table to book an expense claim."),
			"الصف {0}: {1} مطلوب في جدول المصروفات لتسجيل مطالبة المصروفات.",
		)

	def test_registry(self):
		kind = get_kind("expense")
		self.assertTrue(kind.has_queue(MANAGER_USER))
		self.assertFalse(kind.has_queue(EMPLOYEE_USER))
		self.assertFalse(kind.has_queue(TEMP_APPROVER))  # the role alone: nobody routes to him
		self.assertFalse(kind.has_queue(HR_USER))


class TestExpenseApprovalWorkflow(ExpenseApprovalTestCase):
	"""With an active Workflow (a separate `workflow_state` field), decisions are its actions."""

	@classmethod
	def setUpClass(cls):
		# The column is DDL (an implicit commit): add it before any test data exists, and drop it
		# again only after rolling the test data back.
		cls.added_field = False
		if not frappe.db.exists("Custom Field", {"dt": DOCTYPE, "fieldname": "workflow_state"}):
			frappe.get_doc(
				{
					"doctype": "Custom Field",
					"dt": DOCTYPE,
					"fieldname": "workflow_state",
					"label": "Workflow State",
					"fieldtype": "Link",
					"options": "Workflow State",
					"hidden": 1,
					"allow_on_submit": 1,
					"no_copy": 1,
				}
			).insert(ignore_permissions=True)
			cls.added_field = True
		frappe.db.commit()
		super().setUpClass()

	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		cls._drop_workflow()
		if cls.added_field:
			frappe.delete_doc("Custom Field", f"{DOCTYPE}-workflow_state", force=1, ignore_permissions=True)
			frappe.db.sql_ddl(f"ALTER TABLE `tab{DOCTYPE}` DROP COLUMN IF EXISTS `workflow_state`")
			frappe.clear_cache(doctype=DOCTYPE)
		frappe.db.commit()
		super().tearDownClass()

	@classmethod
	def _drop_workflow(cls):
		if frappe.db.exists("Workflow", WORKFLOW):
			frappe.delete_doc("Workflow", WORKFLOW, force=1, ignore_permissions=True)
		frappe.db.delete("Workflow Action", {"reference_doctype": DOCTYPE})
		frappe.cache.hdel("workflow", DOCTYPE)
		frappe.clear_cache(doctype=DOCTYPE)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._drop_workflow()
		super().tearDown()

	def _workflow(self):
		frappe.set_user("Administrator")
		for state in ("Draft", "Approved"):
			if not frappe.db.exists("Workflow State", state):
				frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": state}).insert(
					ignore_permissions=True
				)
		if not frappe.db.exists("Workflow Action Master", "Approve"):
			frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": "Approve"}).insert(
				ignore_permissions=True
			)
		frappe.get_doc(
			{
				"doctype": "Workflow",
				"workflow_name": WORKFLOW,
				"document_type": DOCTYPE,
				"workflow_state_field": "workflow_state",
				"is_active": 1,
				"send_email_alert": 0,
				"states": [
					{"state": "Draft", "doc_status": "0", "allow_edit": "Employee"},
					{
						"state": "Approved",
						"doc_status": "1",
						"allow_edit": "Expense Approver",
						"update_field": "approval_status",
						"update_value": "Approved",
					},
				],
				"transitions": [
					{
						"state": "Draft",
						"action": "Approve",
						"next_state": "Approved",
						"allowed": "Expense Approver",
					}
				],
			}
		).insert(ignore_permissions=True)
		frappe.cache.hdel("workflow", DOCTYPE)

	def test_workflow_expense(self):
		self._workflow()
		name = self._claim()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "workflow_state"), "Draft")
		frappe.set_user(MANAGER_USER)
		self.assertEqual([r["name"] for r in approvals.list(kind="expense")], [name])
		detail = approvals.get("expense", name)
		self.assertEqual(detail["actions"], ["Approve"])
		self.assertEqual(
			detail["action_details"], [{"action": "Approve", "label": "Approve", "is_rejection": False}]
		)

		# frappe alone would let any Expense Approver apply the transition; hr_api's identity check
		# does not.
		frappe.set_user(TEMP_APPROVER)
		with self.assertRaises(frappe.PermissionError):
			approvals.get("expense", name)
		with self.assertRaises(frappe.PermissionError):
			approvals.act("expense", name, "Approve")

		frappe.set_user(MANAGER_USER)
		with patch.object(PWANotification, "send_push_notification") as push:
			self.assertEqual(
				approvals.act("expense", name, "Approve"),
				{"name": name, "status": "Approved", "docstatus": 1},
			)
		push.assert_called_once()
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value(DOCTYPE, name, ["workflow_state", "approval_status", "status"]),
			("Approved", "Approved", "Unpaid"),
		)
		self.assertIn((EXPENSE_PAYABLE_ACCOUNT, 0.0, 16.7, self.seed["employee"]), self._gl(name))
		self.assertEqual(self._notifications(name), [self._approved_message(name)])

	def test_workflow_refusal_rolls_back(self):
		"""PD6 on the workflow path: the transition submits, ERPNext refuses the posting, and nothing
		of the decision remains, the workflow state and HRMS's notification included."""
		self._workflow()
		name = self._claim()
		versions = self._versions(name)
		realtime = len(getattr(frappe.local, "_realtime_log", ()))
		frappe.set_user(MANAGER_USER)
		with (
			patch.object(PWANotification, "send_push_notification") as push,
			patch(POSTING, side_effect=frappe.ValidationError("Posting refused")),
		):
			with self.assertRaisesRegex(frappe.ValidationError, "Posting refused"):
				approvals.act("expense", name, "Approve")
		push.assert_not_called()
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value(DOCTYPE, name, ["docstatus", "approval_status", "workflow_state"]),
			(0, "Draft", "Draft"),
		)
		self.assertEqual(self._versions(name), versions)
		self.assertFalse(frappe.db.exists("Comment", {"reference_name": name, "comment_type": "Workflow"}))
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": name}))
		self.assertEqual(self._notifications(name), [])
		self.assertEqual(len(getattr(frappe.local, "_realtime_log", ())), realtime)
		frappe.set_user(MANAGER_USER)
		with patch.object(PWANotification, "send_push_notification") as push:
			self.assertEqual(approvals.act("expense", name, "Approve")["status"], "Approved")
		push.assert_called_once()

	def test_workflow_self_decision_blocked(self):
		"""PD5 on a workflow site, where HRMS skips its own self-approval check."""
		self._workflow()
		name = self._self_routed_claim(MANAGER_USER, self.seed["manager"])
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.get("expense", name)["actions"], [])
		with self.assertRaisesRegex(frappe.PermissionError, OWN):
			approvals.act("expense", name, "Approve")
		frappe.set_user("Administrator")
		self.assertEqual(self._row(name).docstatus, 0)

	def test_is_rejection(self):
		kind = get_kind("expense")
		self._workflow()
		wf = frappe.get_doc("Workflow", WORKFLOW)
		self.assertFalse(kind.is_rejection(WORKFLOW, wf.transitions[0]))
		wf.append(
			"states",
			{
				"state": "Rejected",
				"doc_status": "1",
				"allow_edit": "Expense Approver",
				"update_field": "approval_status",
				"update_value": "Rejected",
			},
		)
		if not frappe.db.exists("Workflow State", "Rejected"):
			frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": "Rejected"}).insert(
				ignore_permissions=True
			)
		wf.save(ignore_permissions=True)
		frappe.clear_document_cache("Workflow", WORKFLOW)
		self.assertTrue(kind.is_rejection(WORKFLOW, frappe._dict(next_state="Rejected")))
