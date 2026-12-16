"""Employee advances (Plan 4 Task 4): balance, create (PD8, PD15), the advance kind in
requests.mine / get / withdraw (PD7), and never in Approvals (PD4)."""

from unittest.mock import patch

import frappe
from frappe import _
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from future.mobile import custom_fields
from future.mobile.api.v1 import advance, approvals, requests
from future.mobile.kinds import KINDS, get_kind
from future.mobile.tests.payments import clean_payment_entries, pay
from future.mobile.tests.seed import ADVANCE_ACCOUNT, COMPANY, EMPLOYEE_USER, HR_USER, MANAGER_USER, run
from future.mobile.tests.test_expense_routing import clean_claims
from future.mobile.utils import approvers

DOCTYPE = "Employee Advance"
SELF_SERVICE = "Employee Self Service"
REQUEST_ID = "fedcba9876543210fedcba9876543210"
UNAVAILABLE = "Advances are not set up for your company yet. Contact HR."
SEED_USERS = (EMPLOYEE_USER, MANAGER_USER, HR_USER)


class TestAdvance(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		frappe.db.commit()
		cls.employees = [cls.seed["employee"], cls.seed["manager"], cls.seed["hr_employee"]]
		cls.roles = {user: set(frappe.get_roles(user)) for user in SEED_USERS}

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		self._clean()
		for user, roles in self.roles.items():
			added = set(frappe.get_roles(user)) - roles
			if added:
				frappe.get_doc("User", user).remove_roles(*added)
		if frappe.db.get_value("Account", ADVANCE_ACCOUNT, "account_type") != "Receivable":
			frappe.db.set_value("Account", ADVANCE_ACCOUNT, "account_type", "Receivable")

	def _clean(self):
		"""The advances, the Journal/Payment Entries that paid them and their ledger rows, and what
		deleting leaves behind."""
		names = frappe.get_all(DOCTYPE, {"employee": ("in", self.employees)}, pluck="name")
		clean_payment_entries(DOCTYPE, names)
		entries = frappe.get_all(
			"Journal Entry Account",
			filters={"reference_type": DOCTYPE, "reference_name": ("in", names or [""])},
			pluck="parent",
			distinct=True,
		)
		for je in entries:
			if frappe.db.get_value("Journal Entry", je, "docstatus") == 1:
				frappe.get_doc("Journal Entry", je).cancel()
		for je in entries:
			frappe.delete_doc("Journal Entry", je, force=1, ignore_permissions=True)
			for doctype in ("GL Entry", "Payment Ledger Entry", "Advance Payment Ledger Entry"):
				frappe.db.delete(doctype, {"voucher_no": je})
		for name in names:
			frappe.db.delete("Advance Payment Ledger Entry", {"against_voucher_no": name})
		clean_claims(self.employees)
		frappe.db.delete(
			"Deleted Document", {"deleted_doctype": DOCTYPE, "deleted_name": ("in", names or [""])}
		)

	def _create(self, purpose="Client visit", amount="50.000", request_id="", user=EMPLOYEE_USER):
		frappe.set_user(user)
		return advance.create(purpose, amount, request_id)

	def _pay(self, name):
		"""Submit the advance and pay it with HRMS's own Payment Entry, as finance would."""
		frappe.set_user("Administrator")
		doc = frappe.get_doc(DOCTYPE, name)
		doc.docstatus = 1
		doc.save(ignore_version=False)  # submit; frappe skips Version rows under tests otherwise
		pay(DOCTYPE, name)

	# --- registry

	def test_registry(self):
		self.assertIn("advance", KINDS)  # the full list is asserted once, in test_kinds
		kind = get_kind("advance")
		self.assertEqual((kind.doctype, kind.withdraw_removes), (DOCTYPE, True))
		for user in SEED_USERS:
			self.assertFalse(kind.has_queue(user))
			self.assertFalse(kind.can_decide(user, frappe._dict(name="X", employee=self.seed["employee"])))
		self.assertEqual(kind.queue(MANAGER_USER), [])

	def test_hooks_and_track_changes(self):
		events = frappe.get_hooks("doc_events")[DOCTYPE]
		self.assertEqual(events["on_trash"], ["future.mobile.utils.approvers.guard_employee_advance_delete"])
		self.assertEqual(events["after_delete"], ["future.mobile.kinds.base.remove_request_references"])
		self.assertEqual(frappe.get_meta(DOCTYPE).track_changes, 1)
		# A site that unticks track_changes (Customize Form) gets it back on the next migrate.
		frappe.set_user("Administrator")
		make_property_setter(DOCTYPE, None, "track_changes", "0", "Check", for_doctype=True)
		frappe.clear_cache(doctype=DOCTYPE)
		self.addCleanup(custom_fields.ensure_property_setters)
		self.assertEqual(frappe.get_meta(DOCTYPE).track_changes, 0)
		custom_fields.ensure_property_setters()
		self.assertEqual(frappe.get_meta(DOCTYPE).track_changes, 1)

	# --- create

	def test_create_open(self):
		result = self._create()
		self.assertEqual((result["status"], result["duplicate"]), ("Open", False))
		frappe.set_user("Administrator")
		doc = frappe.get_doc(DOCTYPE, result["name"])
		self.assertEqual(
			(doc.employee, doc.company, doc.currency, doc.advance_account, doc.docstatus),
			(self.seed["employee"], COMPANY, "OMR", ADVANCE_ACCOUNT, 0),
		)
		self.assertEqual(
			(doc.advance_amount, doc.purpose, str(doc.posting_date)), (50, "Client visit", nowdate())
		)
		self.assertEqual(doc.owner, EMPLOYEE_USER)
		frappe.set_user(EMPLOYEE_USER)
		rows = requests.mine(kind="advance")
		self.assertEqual(len(rows), 1)
		precision = rows[0]["precision"]
		self.assertEqual(rows[0].pop("pending_with")["label"], "Approver")
		self.assertEqual(
			rows[0],
			{
				"name": result["name"],
				"kind": "advance",
				"title": "Client visit",
				"from_date": nowdate(),
				"to_date": None,
				"days": None,
				"status": "Open",
				"posting_date": nowdate(),
				"amount": 50.0,
				"currency": "OMR",
				"precision": precision,
				"payment_status": None,
			},
		)
		self.assertEqual([r["name"] for r in requests.mine(kind="advance", status="Open")], [result["name"]])
		self.assertEqual(requests.mine(kind="advance", status="Approved"), [])
		self.assertEqual(requests.mine(kind="advance", status="Rejected"), [])
		detail = requests.get("advance", result["name"])
		self.assertEqual(detail["status"], "Open")
		self.assertIsNone(detail["approver"])
		self.assertIsNone(detail["payment_status"])
		self.assertEqual((detail["purpose"], detail["reason"]), ("Client visit", "Client visit"))
		self.assertEqual(
			(
				detail["advance_amount"],
				detail["paid_amount"],
				detail["claimed_amount"],
				detail["return_amount"],
			),
			(50.0, 0.0, 0.0, 0.0),
		)
		self.assertFalse(detail["can_withdraw"])  # stock Employee has no delete (PD7)
		self.assertTrue(detail["withdraw_removes"])
		self.assertEqual(detail["timeline"][0]["action"], "Request created")

	def test_title_is_the_first_sixty_characters(self):
		purpose = "x" * 100
		self._create(purpose=purpose)
		self.assertEqual(requests.mine(kind="advance")[0]["title"], "x" * 60)

	def test_create_validation(self):
		for purpose in ("", "   "):
			with self.subTest(purpose=purpose):
				with self.assertRaisesRegex(frappe.ValidationError, "Enter the purpose of the advance."):
					self._create(purpose=purpose)
		with self.assertRaisesRegex(frappe.ValidationError, "Purpose is too long."):
			self._create(purpose="x" * 1001)
		self._create(purpose="x" * 1000)  # the limit itself is fine
		for amount in ("-1", "0", "0.000", "abc", "", "1e3", "١٢"):
			with self.subTest(amount=amount):
				with self.assertRaisesRegex(frappe.ValidationError, "Enter an amount greater than zero."):
					self._create(amount=amount)
		with self.assertRaisesRegex(frappe.ValidationError, "Invalid request."):
			self._create(amount="1.0001")  # more decimals than the currency has
		with self.assertRaisesRegex(frappe.ValidationError, "Invalid request."):
			self._create(request_id="not-an-id")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count(DOCTYPE, {"employee": self.seed["employee"]}), 1)

	def test_client_fields_ignored(self):
		frappe.set_user(EMPLOYEE_USER)
		result = frappe.call(
			advance.create,
			purpose="Trip",
			amount="20.000",
			employee=self.seed["manager"],
			company="Other",
			advance_account="Cash - ANT",
			currency="USD",
			exchange_rate=3,
			posting_date="2000-01-01",
		)
		frappe.set_user("Administrator")
		doc = frappe.get_doc(DOCTYPE, result["name"])
		self.assertEqual(
			(doc.employee, doc.company, doc.advance_account, doc.currency),
			(self.seed["employee"], COMPANY, ADVANCE_ACCOUNT, "OMR"),
		)
		self.assertEqual(str(doc.posting_date), nowdate())

	def test_payable_advance_account_refused(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Account", ADVANCE_ACCOUNT, "account_type", "Payable")
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._create()
		self.assertEqual(str(ctx.exception), UNAVAILABLE)
		self.assertNotIn("<a", str(ctx.exception))
		self.assertEqual(advance.balance()["unavailable"], UNAVAILABLE)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))
		frappe.db.set_value("Account", ADVANCE_ACCOUNT, "account_type", "Receivable")
		frappe.set_user(EMPLOYEE_USER)
		self.assertIsNone(advance.balance()["unavailable"])

	def test_foreign_currency_advance_account_refused(self):
		"""create books at rate 1 in the company currency: an advance account in another currency is
		refused before anything is written."""
		frappe.set_user("Administrator")
		frappe.db.set_value("Account", ADVANCE_ACCOUNT, "account_currency", "USD")
		self.addCleanup(frappe.db.set_value, "Account", ADVANCE_ACCOUNT, "account_currency", "OMR")
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._create()
		self.assertEqual(str(ctx.exception), UNAVAILABLE)
		self.assertEqual(advance.balance()["unavailable"], UNAVAILABLE)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))
		frappe.db.set_value("Account", ADVANCE_ACCOUNT, "account_currency", "OMR")
		self.assertIsNone(advance.unavailable(COMPANY))

	def test_missing_advance_account_refused(self):
		frappe.set_user("Administrator")
		with patch.object(frappe, "get_cached_value", return_value=("OMR", None)):
			self.assertEqual(advance.unavailable(COMPANY), UNAVAILABLE)
		self.assertEqual(advance.unavailable(None), UNAVAILABLE)
		self.assertIsNone(advance.unavailable(COMPANY))

	# --- balance

	def test_balance_empty(self):
		result = advance.balance()
		self.assertEqual(
			(result["currency"], result["total"], result["unavailable"], result["advances"]),
			("OMR", 0, None, []),
		)
		self.assertIsInstance(result["precision"], int)
		self._create()  # a draft has no balance
		self.assertEqual(advance.balance()["advances"], [])

	def test_balance_after_payment(self):
		name = self._create(purpose="Fuel", amount="75.500")["name"]
		self._pay(name)
		frappe.set_user(EMPLOYEE_USER)
		result = advance.balance()
		self.assertEqual(len(result["advances"]), 1)
		row = result["advances"][0]
		self.assertEqual(
			row,
			{
				"name": name,
				"purpose": "Fuel",
				"posting_date": nowdate(),
				"currency": result["currency"],
				"precision": result["precision"],
				"advance_amount": 75.5,
				"paid_amount": 75.5,
				"balance_amount": 75.5,
				"status": "Paid",
			},
		)
		self.assertEqual(row["balance_amount"], row["advance_amount"])
		self.assertEqual(result["total"], 75.5)
		self.assertEqual(
			result["totals"],
			[{"currency": result["currency"], "precision": result["precision"], "total": 75.5}],
		)
		# The detail follows: submitted is Approved, HRMS's Paid is the payment status.
		detail = requests.get("advance", name)
		self.assertEqual(
			(detail["status"], detail["payment_status"], detail["paid_amount"]), ("Approved", "Paid", 75.5)
		)
		self.assertIn("Request approved", [e["action"] for e in detail["timeline"]])
		self.assertFalse(detail["can_withdraw"])
		self.assertEqual(requests.mine(kind="advance", status="Approved")[0]["payment_status"], "Paid")

	def test_balance_is_only_the_session_employees(self):
		frappe.set_user("Administrator")
		theirs = (
			frappe.get_doc(
				{
					"doctype": DOCTYPE,
					"employee": self.seed["manager"],
					"company": COMPANY,
					"posting_date": nowdate(),
					"purpose": "Salim's",
					"advance_amount": 10,
					"currency": "OMR",
					"exchange_rate": 1,
					"advance_account": ADVANCE_ACCOUNT,
				}
			)
			.insert()
			.name
		)
		self._pay(theirs)
		mine = self._create(amount="5.000")["name"]
		self._pay(mine)
		frappe.set_user(EMPLOYEE_USER)
		# frappe passes only the named arguments: a client `employee` never reaches HRMS.
		result = frappe.call(advance.balance, employee=self.seed["manager"])
		self.assertEqual([a["name"] for a in result["advances"]], [mine])
		self.assertEqual(result["total"], 5)
		frappe.set_user(MANAGER_USER)
		self.assertEqual([a["name"] for a in advance.balance()["advances"]], [theirs])

	# --- PD15

	def test_duplicate_request_id(self):
		first = self._create(request_id=REQUEST_ID)
		again = self._create(purpose="Other", amount="1.000", request_id=REQUEST_ID)
		self.assertEqual(again, {"name": first["name"], "status": "Open", "duplicate": True})
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count(DOCTYPE, {"employee": self.seed["employee"]}), 1)
		self.assertEqual(frappe.db.get_value(DOCTYPE, first["name"], "hr_api_request_id"), REQUEST_ID)
		# Another employee's id is not looked up for this one: the unique index refuses it.
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._create(request_id=REQUEST_ID, user=MANAGER_USER)
		self.assertEqual(str(ctx.exception), "Invalid request.")
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["manager"]}))
		# Once submitted, the duplicate answer follows the advance.
		self._pay(first["name"])
		self.assertEqual(self._create(request_id=REQUEST_ID)["status"], "Approved")

	def test_concurrent_duplicate_hits_the_unique_index(self):
		first = self._create(request_id=REQUEST_ID)
		real = advance._existing
		calls = []

		def existing(employee, request_id, for_update=False):
			calls.append(for_update)
			return real(employee, request_id, for_update) if for_update else None

		with patch.object(advance, "_existing", existing):
			again = self._create(amount="2.000", request_id=REQUEST_ID)
		self.assertEqual(calls, [False, False, True])
		self.assertEqual((again["name"], again["duplicate"]), (first["name"], True))
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count(DOCTYPE, {"employee": self.seed["employee"]}), 1)

	# --- PD4

	def test_never_in_approvals(self):
		name = self._create()["name"]
		for user in (MANAGER_USER, HR_USER):
			with self.subTest(user=user):
				frappe.set_user(user)
				self.assertNotIn("advance", approvals.counts())
				self.assertEqual(approvals.queue("advance"), [])
				with self.assertRaises(frappe.PermissionError):
					approvals.get(kind="advance", name=name)
				with self.assertRaises(frappe.PermissionError):
					approvals.act(kind="advance", name=name, decision="approve")
				with self.assertRaises(frappe.PermissionError):
					requests.get("advance", name)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "docstatus"), 0)

	# --- withdraw (PD7)

	def test_withdraw_needs_delete_permission(self):
		name = self._create()["name"]
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaises(frappe.PermissionError):
			requests.withdraw("advance", name)
		frappe.set_user("Administrator")
		self.assertTrue(frappe.db.exists(DOCTYPE, name))

	def test_withdraw_with_delete_permission(self):
		frappe.set_user("Administrator")
		frappe.get_doc("User", EMPLOYEE_USER).add_roles(SELF_SERVICE)
		name = self._create()["name"]
		self.assertTrue(requests.get("advance", name)["can_withdraw"])
		self.assertEqual(
			requests.withdraw("advance", name), {"name": name, "status": "Cancelled", "removed": True}
		)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, name))
		self.assertFalse(frappe.db.exists("Version", {"ref_doctype": DOCTYPE, "docname": name}))
		# The name is not given out again.
		self.assertNotEqual(self._create()["name"], name)

	def test_withdraw_refuses_submitted_and_others(self):
		frappe.set_user("Administrator")
		frappe.get_doc("User", EMPLOYEE_USER).add_roles(SELF_SERVICE)
		name = self._create()["name"]
		self._pay(name)
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "Only open requests can be withdrawn."):
			requests.withdraw("advance", name)
		his = self._create(user=MANAGER_USER)["name"]
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.PermissionError, "You can only withdraw your own requests."):
			requests.withdraw("advance", his)

	def test_delete_guard(self):
		"""Outside HR a desk or REST delete is a withdrawal: salim (Expense Approver: delete on every
		advance) may not delete fatma's draft; HR passes the guard."""
		name = self._create()["name"]
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc(DOCTYPE, name)
		doc = frappe.get_doc(DOCTYPE, name)
		with self.assertRaisesRegex(frappe.PermissionError, "You can only withdraw your own requests."):
			approvers.guard_employee_advance_delete(doc)
		frappe.set_user(EMPLOYEE_USER)
		approvers.guard_employee_advance_delete(doc)  # her own draft
		doc.docstatus = 1
		with self.assertRaisesRegex(frappe.ValidationError, "Only open requests can be withdrawn."):
			approvers.guard_employee_advance_delete(doc)
		frappe.set_user(HR_USER)
		doc.docstatus = 0
		approvers.guard_employee_advance_delete(doc)  # HR is privileged
		frappe.set_user("Administrator")
		frappe.delete_doc(DOCTYPE, name)
		self.assertFalse(frappe.db.exists(DOCTYPE, name))

	# --- Arabic

	def test_messages_arabic(self):
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "أدخل الغرض من السلفة."):
			self._create(purpose="")
		with self.assertRaisesRegex(frappe.ValidationError, "الغرض طويل جدًا."):
			self._create(purpose="x" * 1001)
		for message in (
			UNAVAILABLE,
			"Employee advance account {0} should be of type {1}.",
			"Exchange Rate cannot be zero.",
		):
			with self.subTest(message):
				self.assertNotEqual(_(message), message)
