"""Expense claims (Plan 4 Task 3): options, the atomic create with private receipts (PD1), the
request id (PD15), receipt download, the expense kind in requests.mine / get / withdraw (PD7)."""

import os
from io import BytesIO
from unittest.mock import patch

import frappe
from frappe.model.meta import get_field_precision
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, cint, getdate, nowdate
from frappe.utils.file_manager import get_files_path
from PIL import Image
from werkzeug.datastructures import FileStorage, MultiDict

from future.mobile import custom_fields
from future.mobile.api.v1 import expense, requests
from future.mobile.kinds import KINDS, get_kind
from future.mobile.kinds.expense import payment_status
from future.mobile.tests.seed import (
	COMPANY,
	EMPLOYEE_USER,
	EXPENSE_PAYABLE_ACCOUNT,
	HR_USER,
	MANAGER_USER,
	run,
)
from future.mobile.tests.test_expense_routing import clean_claims
from future.mobile.utils import approvers
from future.mobile.utils import receipts as receipt_utils

DOCTYPE = "Expense Claim"
FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
SELF_SERVICE = "Employee Self Service"
TEMP_TYPE = "HR API Unconfigured Type"
REQUEST_ID = "0123456789abcdef0123456789abcdef"
PAYABLE_FIELD = "default_expense_claim_payable_account"
UNAVAILABLE = "Expense claims are not set up for your company yet. Contact HR."
DENIED = "You cannot view this receipt."
SEED_USERS = (EMPLOYEE_USER, MANAGER_USER, HR_USER)
EMPLOYEE_FIELDS = ("expense_approver", "department", "date_of_joining")


def fixture(name: str) -> bytes:
	with open(os.path.join(FIXTURES, name), "rb") as f:
		return f.read()


def currency_precision() -> int:
	return cint(get_field_precision(frappe.get_meta(DOCTYPE).get_field("total_claimed_amount")))


def private_files() -> set[str]:
	return set(os.listdir(get_files_path(is_private=1)))


def item(expense_type="Travel", amount="12.500", day=None, description="Taxi", **extra) -> dict:
	return {
		"expense_type": expense_type,
		"expense_date": day or nowdate(),
		"amount": amount,
		"description": description,
		**extra,
	}


class TestExpense(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		# Some tests roll the transaction back (PD1: what a failed request leaves): the seed must
		# not go with it.
		frappe.db.commit()
		cls.employees = [cls.seed["employee"], cls.seed["manager"], cls.seed["hr_employee"]]
		cls.original = {
			e: frappe.db.get_value("Employee", e, EMPLOYEE_FIELDS, as_dict=True) for e in cls.employees
		}
		cls.roles = {user: set(frappe.get_roles(user)) for user in SEED_USERS}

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
		if frappe.db.get_value("Company", COMPANY, PAYABLE_FIELD) != EXPENSE_PAYABLE_ACCOUNT:
			frappe.db.set_value("Company", COMPANY, PAYABLE_FIELD, EXPENSE_PAYABLE_ACCOUNT)
			frappe.clear_document_cache("Company", COMPANY)
		frappe.delete_doc("Expense Claim Type", TEMP_TYPE, force=1, ignore_permissions=True)
		frappe.local.response = frappe._dict()

	def _clean(self):
		"""The claims, their Files and disk files (frappe.delete_doc removes the attachments), and
		what deleting leaves behind."""
		names = frappe.get_all(DOCTYPE, {"employee": ("in", self.employees)}, pluck="name")
		clean_claims(self.employees)
		for name in names:
			for f in frappe.get_all(
				"File", {"attached_to_doctype": DOCTYPE, "attached_to_name": name}, pluck="name"
			):
				frappe.delete_doc("File", f, force=1, ignore_permissions=True)
		deleted = frappe.qb.DocType("Deleted Document")
		matches = None
		for employee in self.employees:
			match = deleted.data.like(f'%"employee": "{employee}"%')
			matches = match if matches is None else matches | match
		for row in (
			frappe.qb.from_(deleted)
			.select(deleted.name, deleted.deleted_name)
			.where((deleted.deleted_doctype == DOCTYPE) & matches)
			.run(as_dict=True)
		):
			frappe.db.delete("Deleted Document", row.name)
			frappe.db.delete(
				"Deleted Document",
				{"deleted_doctype": "File", "data": ("like", f'%"attached_to_name": "{row.deleted_name}"%')},
			)
			frappe.db.delete("Comment", {"reference_doctype": DOCTYPE, "reference_name": row.deleted_name})

	def _create(self, items=None, receipts=(), remark="", request_id="", user=EMPLOYEE_USER, employee=None):
		frappe.set_user(user)
		return expense._create(
			employee or self.seed["employee"],
			items if items is not None else [item()],
			remark,
			request_id,
			list(receipts),
		)

	def _files(self, name):
		return frappe.get_all(
			"File",
			filters={"attached_to_doctype": DOCTYPE, "attached_to_name": name},
			fields=["name", "file_name", "file_url", "is_private", "file_size"],
			order_by="creation asc",
		)

	def _counts(self):
		return frappe.db.count(DOCTYPE), frappe.db.count("File"), private_files()

	# --- registry, fields

	def test_registry(self):
		self.assertEqual(list(KINDS), ["leave", "attendance", "shift", "expense", "advance"])
		kind = get_kind("expense")
		self.assertEqual((kind.doctype, kind.withdraw_removes), (DOCTYPE, True))
		self.assertTrue(kind.has_queue(MANAGER_USER))  # Task 5: the expense Approvals segment

	def test_request_id_field_and_track_changes(self):
		for doctype in (DOCTYPE, "Employee Advance"):
			with self.subTest(doctype):
				df = frappe.get_meta(doctype).get_field("hr_api_request_id")
				self.assertEqual((df.fieldtype, df.unique, df.read_only, df.no_copy), ("Data", 1, 1, 1))
		self.assertEqual(frappe.get_meta(DOCTYPE).track_changes, 1)
		custom_fields.ensure_custom_fields()  # idempotent
		custom_fields.ensure_property_setters()

	# --- options

	def test_options(self):
		frappe.set_user("Administrator")
		frappe.get_doc({"doctype": "Expense Claim Type", "expense_type": TEMP_TYPE}).insert(
			ignore_permissions=True
		)
		frappe.set_user(EMPLOYEE_USER)
		result = expense.options()
		# frappe's precision for a Currency field: 3 where the site's number format is "#,###.###"
		# (hr.local, OMR); the test site keeps frappe's default "#,###.##".
		self.assertEqual((result["currency"], result["precision"]), ("OMR", currency_precision()))
		self.assertEqual(result["approver"]["user"], MANAGER_USER)
		self.assertEqual(result["approver"]["full_name"], "Salim Al-Harthy")
		names = [t["name"] for t in result["types"]]
		self.assertIn("Travel", names)
		self.assertNotIn(TEMP_TYPE, names)
		self.assertEqual(set(result["types"][0]), {"name", "description"})
		self.assertEqual(
			result["limits"], {"max_items": 10, "max_receipts": 5, "max_receipt_bytes": 1_572_864}
		)
		self.assertIsNone(result["unavailable"])

	# --- create

	def test_create_with_two_receipts(self):
		before = private_files()
		result = self._create(
			[item(), item("Food", "4.200", description="Lunch")],
			[fixture("receipt_gps.jpg"), fixture("receipt.png")],
			remark="Client visit",
		)
		self.assertEqual(result["status"], "Open")
		self.assertEqual((result["receipts"], result["duplicate"]), (2, False))
		frappe.set_user("Administrator")
		doc = frappe.get_doc(DOCTYPE, result["name"])
		self.assertEqual((doc.employee, doc.expense_approver), (self.seed["employee"], MANAGER_USER))
		self.assertEqual((doc.approval_status, doc.docstatus, doc.owner), ("Draft", 0, EMPLOYEE_USER))
		self.assertEqual(getdate(doc.posting_date), getdate(nowdate()))
		self.assertEqual((doc.company, doc.payable_account), (COMPANY, EXPENSE_PAYABLE_ACCOUNT))
		self.assertEqual(doc.cost_center, "Main - ANT")
		self.assertEqual(doc.remark, "Client visit")
		self.assertEqual(doc.total_claimed_amount, 16.7)
		for row in doc.expenses:
			self.assertEqual(row.sanctioned_amount, row.amount)
			self.assertEqual(row.cost_center, "Main - ANT")
		files = self._files(doc.name)
		self.assertEqual([f.file_name for f in files], ["receipt-1.jpg", "receipt-2.png"])
		self.assertTrue(all(f.is_private for f in files))
		self.assertTrue(all(f.file_url.startswith("/private/files/") for f in files))
		self.assertEqual(len(private_files() - before), 2)
		stored = frappe.get_doc("File", files[0].name).get_content()
		image = Image.open(BytesIO(stored))
		self.assertEqual(image.format, "JPEG")
		self.assertEqual(len(image.getexif()), 0)
		self.assertNotIn(b"Exif", stored)
		self.assertNotIn(b"TestCam", stored)
		self.assertEqual(
			Image.open(BytesIO(frappe.get_doc("File", files[1].name).get_content())).format, "PNG"
		)
		# HRMS's own notification to the approver, sent once the receipts were stored.
		messages = frappe.get_all(
			"PWA Notification",
			filters={"reference_document_name": doc.name, "to_user": MANAGER_USER},
			pluck="message",
		)
		self.assertEqual(len(messages), 1)
		self.assertIn("raised a new", messages[0])

	def test_create_without_receipts(self):
		result = self._create()
		self.assertEqual((result["status"], result["receipts"]), ("Open", 0))
		self.assertEqual(self._files(result["name"]), [])

	def test_client_fields_ignored(self):
		frappe.set_user(EMPLOYEE_USER)
		extra = {
			"employee": self.seed["manager"],
			"expense_approver": HR_USER,
			"company": "Other",
			"approval_status": "Approved",
			"sanctioned_amount": 999,
			"cost_center": "Nope",
		}
		result = frappe.call(
			expense.create,
			items=frappe.as_json([item(**extra)]),
			remark="",
			**extra,
			payable_account="Nope",
		)
		frappe.set_user("Administrator")
		doc = frappe.get_doc(DOCTYPE, result["name"])
		self.assertEqual((doc.employee, doc.expense_approver), (self.seed["employee"], MANAGER_USER))
		self.assertEqual((doc.company, doc.approval_status, doc.docstatus), (COMPANY, "Draft", 0))
		self.assertEqual(doc.expenses[0].sanctioned_amount, 12.5)
		self.assertEqual(doc.expenses[0].cost_center, "Main - ANT")

	def test_endpoint_refuses_items_that_are_not_a_list(self):
		frappe.set_user(EMPLOYEE_USER)
		for items in ("{}", "not json", '"Travel"', "null"):
			with self.subTest(items), self.assertRaisesRegex(frappe.ValidationError, "Invalid request."):
				expense.create(items)

	def test_failed_receipt_leaves_nothing(self):
		before = self._counts()
		with self.assertRaisesRegex(frappe.ValidationError, "Receipt 2 is not a JPG or PNG image."):
			self._create(receipts=[fixture("receipt_gps.jpg"), fixture("corrupt.jpg")])
		frappe.db.rollback()
		self.assertEqual(self._counts(), before)

	def test_failure_after_files_written_cleans_disk(self):
		before = self._counts()
		real = expense._attach
		written = []

		def attach(claim, file_name, content):
			if written:
				raise frappe.ValidationError("disk full")
			real(claim, file_name, content)
			url = frappe.db.get_value("File", {"attached_to_name": claim}, "file_url")
			written.append(get_files_path(url.rsplit("/", 1)[1], is_private=1))

		with (
			patch.object(expense, "_attach", attach),
			self.assertRaisesRegex(frappe.ValidationError, "disk full"),
		):
			self._create(receipts=[fixture("receipt_gps.jpg"), fixture("receipt.png")])
		self.assertTrue(os.path.exists(written[0]))
		# HRMS's push to the approver (which no rollback recalls) was held back: nobody is told
		# about a claim that does not exist.
		self.assertFalse(
			frappe.db.exists(
				"PWA Notification", {"to_user": MANAGER_USER, "reference_document_type": DOCTYPE}
			)
		)
		frappe.db.rollback()
		self.assertFalse(os.path.exists(written[0]))
		self.assertEqual(self._counts(), before)

	def test_limits(self):
		cases = {
			"A claim can have at most 5 receipts.": {"receipts": [fixture("receipt.png")] * 6},
			"Receipt 1 is larger than 1.5 MB.": {"receipts": [b"\xff\xd8\xff" + b"\0" * 1_572_862]},
			"Receipt 1 is not a JPG or PNG image.": {"receipts": [fixture("receipt.gif")]},
			"A claim can have at most 10 expenses.": {"items": [item()] * 11},
			"Enter an amount greater than zero.": {"items": [item(amount="0")]},
			"An expense date cannot be in the future.": {"items": [item(day=str(add_days(nowdate(), 1)))]},
			"Expense type Nope is not set up for your company. Contact HR.": {
				"items": [item(expense_type="Nope")]
			},
			"Add at least one expense.": {"items": []},
			"Description is too long.": {"items": [item(description="x" * 501)]},
			"Remark is too long.": {"remark": "x" * 1001},
			"Invalid request.": {"request_id": "not-an-id"},
		}
		before = frappe.db.count(DOCTYPE), frappe.db.count("File"), private_files()
		for message, kwargs in cases.items():
			with self.subTest(message):
				with self.assertRaises(frappe.ValidationError) as ctx:
					self._create(**kwargs)
				self.assertEqual(str(ctx.exception), message)
				frappe.set_user("Administrator")
				self.assertEqual((frappe.db.count(DOCTYPE), frappe.db.count("File"), private_files()), before)
		# Exactly at the limits is fine: 5 receipts, 10 items, 500 characters.
		result = self._create([item(description="x" * 500)] * 10, [fixture("receipt.png")] * 5)
		self.assertEqual(result["receipts"], 5)

	def test_amount_and_date_formats(self):
		for amount in ("-1", "abc", "1,5", "\u0661\u0662\u066b\u0665", "", None, True):
			with (
				self.subTest(amount),
				self.assertRaisesRegex(frappe.ValidationError, "Enter an amount greater than zero."),
			):
				self._create([item(amount=amount)])
		with self.assertRaisesRegex(frappe.ValidationError, "Invalid request."):
			self._create([item(amount="1.0001")])  # more decimals than the currency has
		for day in ("07-10-2026", "2026-13-01", "yesterday"):
			with self.subTest(day), self.assertRaisesRegex(frappe.ValidationError, "Invalid date."):
				self._create([item(day=day)])
		joining = self.original[self.seed["employee"]].date_of_joining
		with self.assertRaisesRegex(
			frappe.ValidationError, "An expense date cannot be before your joining date."
		):
			self._create([item(day=str(add_days(joining, -1)))])
		result = self._create([item(amount="7.25", day=str(joining))])
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, result["name"], "total_claimed_amount"), 7.25)

	def test_same_request_id_returns_existing(self):
		first = self._create(receipts=[fixture("receipt.png")], request_id=REQUEST_ID)
		files = frappe.db.count("File")
		again = self._create([item("Food", "1.000")], [fixture("receipt_gps.jpg")] * 2, request_id=REQUEST_ID)
		self.assertEqual(again, {"name": first["name"], "status": "Open", "receipts": 1, "duplicate": True})
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count("File"), files)
		self.assertEqual(frappe.db.count(DOCTYPE, {"employee": self.seed["employee"]}), 1)
		self.assertEqual(frappe.db.get_value(DOCTYPE, first["name"], "hr_api_request_id"), REQUEST_ID)
		# Another employee's id is not looked up for this one: the unique index refuses it.
		frappe.db.set_value("Employee", self.seed["manager"], "expense_approver", HR_USER)
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._create(request_id=REQUEST_ID, user=MANAGER_USER, employee=self.seed["manager"])
		self.assertEqual(str(ctx.exception), "Invalid request.")
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["manager"]}))

	def test_concurrent_duplicate_hits_the_unique_index(self):
		"""The request id was committed by a concurrent request after both checks: the index refuses
		the insert, and the answer is the existing claim."""
		first = self._create(request_id=REQUEST_ID)
		real = expense._existing
		calls = []

		def existing(employee, request_id, for_update=False):
			calls.append(for_update)
			return real(employee, request_id, for_update) if for_update else None

		with patch.object(expense, "_existing", existing):
			again = self._create([item("Food", "2.000")], [fixture("receipt.png")], request_id=REQUEST_ID)
		self.assertEqual(calls, [False, False, True])
		self.assertEqual((again["name"], again["duplicate"], again["receipts"]), (first["name"], True, 0))
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count(DOCTYPE, {"employee": self.seed["employee"]}), 1)
		self.assertEqual(self._files(first["name"]), [])

	def test_unconfigured_payable_account(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Company", COMPANY, PAYABLE_FIELD, None)
		frappe.clear_document_cache("Company", COMPANY)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(expense.options()["unavailable"], UNAVAILABLE)
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._create(receipts=[fixture("receipt.png")])
		self.assertEqual(str(ctx.exception), UNAVAILABLE)

	def test_no_approver(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["employee"], "expense_approver", None)
		frappe.set_user(EMPLOYEE_USER)
		self.assertIsNone(expense.options()["approver"])
		with self.assertRaisesRegex(
			frappe.ValidationError, "No expense approver is set for you. Contact HR."
		):
			self._create()

	# --- receipts

	def _receipt(self, name, file):
		frappe.local.response = frappe._dict()
		expense.receipt(name, file)
		return frappe.local.response

	def test_receipt_access(self):
		mine = self._create(receipts=[fixture("receipt_gps.jpg"), fixture("receipt.png")])["name"]
		files = self._files(mine)
		frappe.set_user(EMPLOYEE_USER)
		response = self._receipt(mine, files[1].name)
		self.assertEqual((response.type, response.display_content_as), ("download", "inline"))
		self.assertEqual((response.content_type, response.filename), ("image/png", "receipt-2.png"))
		self.assertTrue(response.filecontent.startswith(receipt_utils.PNG_MAGIC))
		self.assertEqual(len(response.filecontent), files[1].file_size)
		self.assertEqual(self._receipt(mine, files[0].name).content_type, "image/jpeg")
		# The approver (can_decide_expense) and HR who may read the claim.
		for user in (MANAGER_USER, HR_USER):
			frappe.set_user(user)
			self.assertEqual(self._receipt(mine, files[1].name).content_type, "image/png")
		# salim's own claim, routed to huda.
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["manager"], "expense_approver", HR_USER)
		his = self._create(
			receipts=[fixture("receipt.png")], user=MANAGER_USER, employee=self.seed["manager"]
		)["name"]
		his_file = self._files(his)[0].name
		frappe.set_user(EMPLOYEE_USER)
		attempts = {
			"his claim": (his, his_file),
			"his file through my claim": (mine, his_file),
			"no such claim": ("HR-EXP-NOPE", files[0].name),
			"no such file": (mine, "nope"),
			"a path": (mine, "../../site_config.json"),
			"a file url": (mine, frappe.db.get_value("File", files[0].name, "file_url")),
		}
		for label, (name, file) in attempts.items():
			with self.subTest(label), self.assertRaisesRegex(frappe.PermissionError, DENIED):
				self._receipt(name, file)
		# The approver is re-checked: once salim is no longer fatma's legitimate approver, the
		# claim still routed to him is not his to open.
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["employee"], "expense_approver", HR_USER)
		frappe.set_user(MANAGER_USER)
		with self.assertRaisesRegex(frappe.PermissionError, DENIED):
			self._receipt(mine, files[0].name)

	# --- requests.mine / get / withdraw

	def test_disk_names_are_unique(self):
		"""Every claim's first receipt is receipt-1.jpg, but never on disk: frappe's disk name is
		check-then-write, so two concurrent creates must not share a path."""
		other = BytesIO()
		Image.new("RGB", (30, 30), "navy").save(other, "JPEG")
		first = self._create(receipts=[fixture("receipt_gps.jpg")])["name"]
		second = self._create(receipts=[other.getvalue()])["name"]
		urls = []
		for name in (first, second):
			[f] = self._files(name)
			self.assertEqual(f.file_name, "receipt-1.jpg")
			disk = f.file_url.rsplit("/", 1)[1]
			self.assertRegex(disk, r"^receipt-1-[0-9a-z]{16}\.jpg$")
			self.assertTrue(os.path.exists(get_files_path(disk, is_private=1)))
			urls.append(f.file_url)
			frappe.set_user(EMPLOYEE_USER)
			self.assertEqual(self._receipt(name, f.name).filename, "receipt-1.jpg")
			frappe.set_user("Administrator")
		self.assertNotEqual(urls[0], urls[1])

	def test_endpoint_ignores_a_client_file_size(self):
		"""frappe's File.validate copies a `file_size` form field over the measured size; the
		endpoint drops it."""
		raw = fixture("receipt.png")
		storage = FileStorage(stream=BytesIO(raw), filename="anything.gif", name="receipts")
		request = frappe._dict(
			files=MultiDict([("receipts", storage)]), headers={}
		)  # frappe 16 get_url reads headers
		frappe.set_user(EMPLOYEE_USER)
		frappe.form_dict.file_size = 1
		with patch.object(frappe.local, "request", request, create=True):
			result = expense.create(frappe.as_json([item()]))
		self.assertEqual(result["receipts"], 1)
		frappe.set_user("Administrator")
		[f] = self._files(result["name"])
		stored = frappe.get_doc("File", f.name).get_content()
		self.assertEqual(f.file_size, len(stored))
		self.assertGreater(f.file_size, 1)
		self.assertEqual(f.file_name, "receipt-1.png")
		self.assertNotIn("file_size", frappe.form_dict)

	def test_mine_reads_the_page_types_in_one_query(self):
		for n in range(3):
			self._create([item(), item("Food", "1.000")] if n else [item("Calls", "2.000")])
		frappe.set_user(EMPLOYEE_USER)
		real = frappe.db.sql
		detail_queries = []

		def sql(query, *args, **kwargs):
			if "Expense Claim Detail" in str(query):
				detail_queries.append(query)
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", sql):
			rows = requests.mine(kind="expense")
		self.assertEqual(len(detail_queries), 1)
		self.assertEqual(
			[(r["title"], r["item_count"]) for r in rows], [("Travel", 2), ("Travel", 2), ("Calls", 1)]
		)
		self.assertNotIn("_types", rows[0])
		# Other kinds keep the default (nothing to prefetch).
		self.assertIsNone(get_kind("leave").prefetch_summaries([]))

	def test_mine_and_get(self):
		name = self._create(
			[item(), item("Food", "4.200", description="<p>Lunch &amp; tea</p>")],
			[fixture("receipt.png")],
			remark="Client visit",
		)["name"]
		frappe.set_user(EMPLOYEE_USER)
		rows = requests.mine(kind="expense")
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row.pop("pending_with")["label"], "Approver")
		self.assertEqual(
			row,
			{
				"name": name,
				"kind": "expense",
				"title": "Travel",
				"from_date": nowdate(),
				"to_date": None,
				"days": None,
				"status": "Open",
				"posting_date": nowdate(),
				"amount": 16.7,
				"currency": "OMR",
				"precision": currency_precision(),
				"item_count": 2,
				"payment_status": None,
			},
		)
		self.assertEqual([r["name"] for r in requests.mine(kind="expense", status="Open")], [name])
		self.assertEqual(requests.mine(kind="expense", status="Approved"), [])
		detail = requests.get("expense", name)
		self.assertEqual(detail["status"], "Open")
		self.assertEqual(detail["approver"], {"user": MANAGER_USER, "full_name": "Salim Al-Harthy"})
		self.assertEqual(
			detail["items"][1],
			{
				"expense_type": "Food",
				"expense_date": nowdate(),
				"amount": 4.2,
				"sanctioned_amount": 4.2,
				"description": "Lunch & tea",
			},
		)
		self.assertEqual((detail["total_claimed_amount"], detail["total_sanctioned_amount"]), (16.7, 16.7))
		self.assertEqual(detail["receipts"][0]["file_name"], "receipt-1.png")
		self.assertEqual(set(detail["receipts"][0]), {"file", "file_name", "file_size"})
		self.assertEqual((detail["remark"], detail["reason"]), ("Client visit", "Client visit"))
		self.assertIsNone(detail["payment_status"])
		self.assertFalse(detail["can_withdraw"])  # stock Employee has no delete (PD7)
		self.assertTrue(detail["withdraw_removes"])
		self.assertEqual(detail["timeline"][0]["action"], "Request created")
		# The approver opens it too.
		frappe.set_user(MANAGER_USER)
		self.assertFalse(requests.get("expense", name)["can_withdraw"])

	def test_status_mapping(self):
		kind = get_kind("expense")
		row = frappe._dict(docstatus=0, approval_status="Draft", status="Draft")
		self.assertEqual(kind.status(row), "Open")
		self.assertTrue(kind.is_open(row))
		for approval in ("Approved", "Rejected"):
			self.assertEqual(kind.status(frappe._dict(row, approval_status=approval)), approval)
			self.assertFalse(kind.is_open(frappe._dict(row, approval_status=approval)))
			self.assertEqual(kind.status(frappe._dict(row, docstatus=1, approval_status=approval)), approval)
		self.assertEqual(kind.status(frappe._dict(row, docstatus=2, approval_status="Approved")), "Cancelled")
		paid = frappe._dict(docstatus=1, approval_status="Approved", status="Unpaid")
		self.assertEqual(payment_status(paid), "Unpaid")
		self.assertIsNone(payment_status(frappe._dict(paid, approval_status="Rejected", status="Rejected")))
		self.assertIsNone(payment_status(frappe._dict(paid, docstatus=0, status="Draft")))
		self.assertEqual(kind.status_filters("Open"), {"docstatus": 0, "approval_status": "Draft"})
		self.assertEqual(kind.status_filters("Cancelled"), {"docstatus": 2})

	def test_withdraw_needs_delete_permission(self):
		name = self._create()["name"]
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaises(frappe.PermissionError):
			requests.withdraw("expense", name)
		self.assertTrue(frappe.db.exists(DOCTYPE, name))

	def test_withdraw_with_delete_permission(self):
		frappe.set_user("Administrator")
		frappe.get_doc("User", EMPLOYEE_USER).add_roles(SELF_SERVICE)
		before = private_files()
		name = self._create(receipts=[fixture("receipt_gps.jpg"), fixture("receipt.png")])["name"]
		paths = [get_files_path(f.file_url.rsplit("/", 1)[1], is_private=1) for f in self._files(name)]
		self.assertTrue(all(os.path.exists(p) for p in paths))
		frappe.set_user(EMPLOYEE_USER)
		self.assertTrue(requests.get("expense", name)["can_withdraw"])
		self.assertEqual(
			requests.withdraw("expense", name), {"name": name, "status": "Cancelled", "removed": True}
		)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, name))
		self.assertEqual(self._files(name), [])
		self.assertFalse(any(os.path.exists(p) for p in paths))
		self.assertEqual(private_files(), before)
		self.assertFalse(frappe.db.exists("PWA Notification", {"reference_document_name": name}))
		# The name is not given out again.
		self.assertNotEqual(self._create()["name"], name)

	def test_withdraw_refuses_decided_and_others(self):
		frappe.set_user("Administrator")
		frappe.get_doc("User", EMPLOYEE_USER).add_roles(SELF_SERVICE)
		name = self._create()["name"]
		frappe.db.set_value(DOCTYPE, name, "approval_status", "Approved")
		frappe.set_user(EMPLOYEE_USER)
		self.assertFalse(requests.get("expense", name)["can_withdraw"])
		with self.assertRaisesRegex(frappe.ValidationError, "Only open requests can be withdrawn."):
			requests.withdraw("expense", name)
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["manager"], "expense_approver", HR_USER)
		his = self._create(user=MANAGER_USER, employee=self.seed["manager"])["name"]
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.PermissionError, "You can only withdraw your own requests."):
			requests.withdraw("expense", his)

	def test_delete_guard(self):
		"""Outside HR a desk or REST delete is a withdrawal: salim (Expense Approver: delete on every
		claim) may not delete fatma's draft; HR may."""
		name = self._create()["name"]
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc(DOCTYPE, name)
		# The guard itself, whatever frappe's permission check says first.
		doc = frappe.get_doc(DOCTYPE, name)
		with self.assertRaisesRegex(frappe.PermissionError, "You can only withdraw your own requests."):
			approvers.guard_expense_claim_delete(doc)
		frappe.set_user(EMPLOYEE_USER)
		approvers.guard_expense_claim_delete(doc)  # her own open draft
		doc.approval_status = "Rejected"
		with self.assertRaisesRegex(frappe.ValidationError, "Only open requests can be withdrawn."):
			approvers.guard_expense_claim_delete(doc)
		frappe.set_user("Administrator")
		self.assertTrue(frappe.db.exists(DOCTYPE, name))
		frappe.set_user(HR_USER)
		frappe.delete_doc(DOCTYPE, name)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, name))

	def test_hooks_registered(self):
		events = frappe.get_hooks("doc_events")[DOCTYPE]
		self.assertEqual(events["on_trash"], ["future.mobile.utils.approvers.guard_expense_claim_delete"])
		self.assertEqual(events["after_delete"], ["future.mobile.kinds.base.remove_request_references"])

	# --- Arabic

	def test_messages_arabic(self):
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "يمكن أن تتضمن المطالبة 5 إيصالات كحد أقصى."):
			self._create(receipts=[fixture("receipt.png")] * 6)
		with self.assertRaisesRegex(frappe.ValidationError, "الإيصال 1 ليس صورة بصيغة JPG أو PNG."):
			self._create(receipts=[fixture("receipt.gif")])


class TestReceipts(IntegrationTestCase):
	def test_sniff(self):
		self.assertEqual(receipt_utils.sniff(fixture("receipt_gps.jpg")), "image/jpeg")
		self.assertEqual(receipt_utils.sniff(fixture("receipt.png")), "image/png")
		self.assertIsNone(receipt_utils.sniff(fixture("receipt.gif")))
		self.assertIsNone(receipt_utils.sniff(b""))

	def test_normalise_strips_exif_and_keeps_pixels(self):
		name, data = receipt_utils.normalise_receipt(fixture("receipt_gps.jpg"), 3)
		self.assertEqual(name, "receipt-3.jpg")
		image = Image.open(BytesIO(data))
		self.assertEqual((image.format, image.size), ("JPEG", (64, 48)))
		self.assertEqual(len(image.getexif()), 0)
		self.assertNotIn("icc_profile", image.info)
		name, data = receipt_utils.normalise_receipt(fixture("receipt.png"), 1)
		self.assertEqual(name, "receipt-1.png")
		self.assertEqual(Image.open(BytesIO(data)).format, "PNG")

	def test_orientation_applied(self):
		"""An EXIF orientation is applied to the pixels before the EXIF goes."""
		exif = Image.Exif()
		exif[0x0112] = 6  # rotate 90 CW on display
		out = BytesIO()
		Image.new("RGB", (40, 20), "white").save(out, "JPEG", exif=exif.tobytes())
		_, data = receipt_utils.normalise_receipt(out.getvalue(), 1)
		self.assertEqual(Image.open(BytesIO(data)).size, (20, 40))

	def test_refused(self):
		jpeg = fixture("receipt_gps.jpg")
		png = fixture("receipt.png")
		cases = {
			"corrupt": fixture("corrupt.jpg"),
			"truncated jpeg": jpeg[: len(jpeg) - 200],
			"truncated png": png[:-20],
			"png magic, jpeg body": receipt_utils.PNG_MAGIC + jpeg[3:],
			"gif": fixture("receipt.gif"),
		}
		for label, raw in cases.items():
			with (
				self.subTest(label),
				self.assertRaisesRegex(frappe.ValidationError, "Receipt 2 is not a JPG or PNG image."),
			):
				receipt_utils.normalise_receipt(raw, 2)
		# A small file that declares a canvas just past MAX_PIXELS (16 MP).
		self.assertEqual(receipt_utils.MAX_PIXELS, 16_000_000)
		out = BytesIO()
		Image.new("1", (4001, 4000)).save(out, "PNG")
		self.assertLess(len(out.getvalue()), receipt_utils.MAX_RECEIPT_BYTES)
		with self.assertRaisesRegex(frappe.ValidationError, "Receipt 1 is not a JPG or PNG image."):
			receipt_utils.normalise_receipt(out.getvalue(), 1)
		with self.assertRaisesRegex(frappe.ValidationError, "Receipt 4 is larger than 1.5 MB."):
			receipt_utils.normalise_receipt(b"\x89PNG" + b"\0" * receipt_utils.MAX_RECEIPT_BYTES, 4)

	def test_reencoded_too_large(self):
		"""Re-encoding can grow an image past the limit: refused with the size sentence, never
		stored (nor left to frappe's own HTML size error)."""
		with (
			patch.object(receipt_utils, "_encode", return_value=b"x" * (receipt_utils.MAX_RECEIPT_BYTES + 1)),
			self.assertRaises(frappe.ValidationError) as ctx,
		):
			receipt_utils.normalise_receipt(fixture("receipt.png"), 2)
		self.assertEqual(str(ctx.exception), "Receipt 2 is larger than 1.5 MB.")
		with patch.object(receipt_utils, "_encode", return_value=b"x" * receipt_utils.MAX_RECEIPT_BYTES):
			self.assertEqual(len(receipt_utils.normalise_receipt(fixture("receipt.png"), 2)[1]), 1_572_864)
