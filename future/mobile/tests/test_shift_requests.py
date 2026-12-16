"""Shift Requests: options, create, my list and detail (kind "shift"), the approver-only status
guard (D5), legitimate shift approvers (D4), and re-routing open drafts after a routing change."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
import frappe.client
from frappe.api import v1 as rest
from frappe.core.doctype.data_import.importer import Importer
from frappe.desk.doctype.bulk_update import bulk_update
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, nowdate
from hrms.hr.doctype.shift_request.shift_request import OverlappingShiftRequestError

from future.mobile.api.v1 import attendance, leave, requests, shift
from future.mobile.kinds import KINDS, get_kind
from future.mobile.tests.seed import EMPLOYEE_USER, EVENING_SHIFT, HR_USER, MANAGER_USER, SHIFT_TYPE, run
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_attendance_requests import clean_requests
from future.mobile.tests.test_leave import _free_week
from future.mobile.utils import approvers

DOCTYPE = "Shift Request"
OTHER_APPROVER = "khalid.shift@alnoor.test"
HR_MANAGER = "mariam.shift@alnoor.test"
NEW_NOT_DRAFT = "A new shift request must be a draft."
STATUS_GUARD = "Only the approver can change a shift request's status."
NO_APPROVER = "No shift request approver is set for you. Contact HR."
NO_WITHDRAW = "A shift request cannot be withdrawn. Ask your approver to reject it."
REROUTED = "Re-routed to the employee's current shift approver"
EMPLOYEE_FIXED = "You cannot change the employee of a request."
LWP = "Leave Without Pay"
EMPLOYEE_FIELDS = ("shift_request_approver", "default_shift", "department", "leave_approver", "cell_number")
DETAIL_KEYS = {
	"name",
	"kind",
	"title",
	"employee",
	"employee_name",
	"shift_type",
	"shift_start",
	"shift_end",
	"from_date",
	"to_date",
	"days",
	"status",
	"posting_date",
	"reason",
	"approver",
	"can_withdraw",
	"timeline",
	"withdraw_removes",
	"progress",
}
SUMMARY_KEYS = {
	"name",
	"kind",
	"title",
	"from_date",
	"to_date",
	"days",
	"status",
	"posting_date",
	"pending_with",
}


def clean_shift_requests(employees) -> None:
	"""Cancel, then delete, the employees' Shift Requests with the Shift Assignments they created and
	whatever references them."""
	for name in frappe.get_all(DOCTYPE, {"employee": ("in", employees), "docstatus": 1}, pluck="name"):
		frappe.get_doc(DOCTYPE, name).cancel()
	for name in frappe.get_all(DOCTYPE, {"employee": ("in", employees)}, pluck="name"):
		frappe.db.delete("Shift Assignment", {"shift_request": name})
		for doctype, field in (
			("Comment", "reference_name"),
			("Version", "docname"),
			("DocShare", "share_name"),
			("PWA Notification", "reference_document_name"),
			("Notification Log", "document_name"),
			("Error Log", "reference_name"),
		):
			frappe.db.delete(doctype, {field: name})
		frappe.db.delete(DOCTYPE, name)


def _importer():
	"""The Importer state insert_record and update_record read (frappe 16 adds the tree-alias
	attributes), without a Data Import file."""
	return SimpleNamespace(
		doctype=DOCTYPE,
		data_import=frappe._dict(doctype="Data Import", name="hr-api-test", submit_after_import=0),
		_uses_tree_aliases=False,
		_tree_parent_field=None,
		_tree_alias_field=None,
		_inserted_name_map={},
		_id_fieldname="name",
	)


class ShiftTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)
		_ensure_user(OTHER_APPROVER, "Khalid", ["Employee", "Leave Approver"])
		_ensure_user(HR_MANAGER, "Mariam", ["Employee", "HR Manager"])
		cls.employees = [cls.seed["employee"], cls.seed["manager"], cls.seed["hr_employee"]]
		cls.original = {
			e: frappe.db.get_value("Employee", e, EMPLOYEE_FIELDS, as_dict=True) for e in cls.employees
		}

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for user in (OTHER_APPROVER, HR_MANAGER):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		self._clean()
		for employee, values in self.original.items():
			frappe.db.set_value("Employee", employee, dict(values))
		self._drop_departments()

	def _clean(self):
		clean_shift_requests(self.employees)

	def _drop_departments(self):
		for name in frappe.get_all(
			"Department", {"department_name": ("like", "HR API Shift%")}, pluck="name", order_by="lft desc"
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
				"shift_request_approver": [{"approver": a} for a in approvers],
				**({"parent_department": parent} if parent else {}),
			}
		).insert(ignore_permissions=True)
		return doc.name

	def _day(self, offset=0) -> str:
		return str(add_days(self.monday, offset))

	def _create(self, offset=0, until="same", shift_type=EVENING_SHIFT, user=EMPLOYEE_USER) -> str:
		"""A request of `user`'s; `until` "same" is a one-day request, None an open-ended one."""
		frappe.set_user(user)
		to = self._day(offset) if until == "same" else (None if until is None else self._day(until))
		return shift.request_create(shift_type, self._day(offset), to)["name"]

	def _approver(self, name):
		return frappe.db.get_value(DOCTYPE, name, "approver")

	def _status(self, name):
		return frappe.db.get_value(DOCTYPE, name, "status")


class TestShiftRequests(ShiftTestCase):
	# --- registry

	def test_registry(self):
		self.assertEqual(
			list(KINDS),
			["leave", "attendance", "compoff", "shift", "expense", "advance", "resignation"],
		)
		kind = get_kind("shift")
		self.assertEqual((kind.key, kind.doctype), ("shift", DOCTYPE))
		self.assertIs(kind.withdraw_removes, False)
		allowed = frappe.allowed_http_methods_for_whitelisted_func
		self.assertEqual(allowed[shift.request_options], ["GET"])
		self.assertEqual(allowed[shift.request_create], ["POST"])

	def test_hooks_and_track_changes(self):
		events = frappe.get_hooks("doc_events")[DOCTYPE]
		self.assertIn("future.mobile.utils.approvers.validate_shift_request_status", events["validate"])
		self.assertEqual(frappe.get_meta(DOCTYPE).track_changes, 1)

	# --- options

	def test_options_types_exclude_default_shift(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["employee"], "default_shift", SHIFT_TYPE)
		expected = frappe.get_all(
			"Shift Type", {"name": ("!=", SHIFT_TYPE)}, pluck="name", order_by="start_time, name"
		)
		frappe.set_user(EMPLOYEE_USER)
		types = shift.request_options()["shift_types"]
		self.assertEqual([t["name"] for t in types], expected)
		self.assertEqual(expected, [EVENING_SHIFT])  # the seeded types
		self.assertEqual(types[0], {"name": EVENING_SHIFT, "start": "17:00", "end": "23:00"})

	def test_options_without_default_shift_list_every_type_by_start(self):
		names = [t["name"] for t in shift.request_options()["shift_types"]]
		self.assertLess(names.index(SHIFT_TYPE), names.index(EVENING_SHIFT))  # 08:00 before 17:00

	def test_options_approver_is_salim(self):
		options = shift.request_options()
		self.assertEqual(set(options), {"shift_types", "approver", "current_shift"})
		self.assertEqual(options["approver"], {"user": MANAGER_USER, "full_name": "Salim Al-Harthy"})
		# fatma's open-ended General assignment covers today.
		self.assertEqual(options["current_shift"], {"name": SHIFT_TYPE, "start": "08:00", "end": "17:00"})

	def test_options_approver_falls_back_to_the_first_department_row(self):
		dept = self._department("HR API Shift Dept", [OTHER_APPROVER, MANAGER_USER])
		frappe.db.set_value(
			"Employee", self.seed["employee"], {"department": dept, "shift_request_approver": None}
		)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(shift.request_options()["approver"]["user"], OTHER_APPROVER)
		frappe.set_user("Administrator")
		frappe.db.delete("Department Approver", {"parent": dept})
		frappe.set_user(EMPLOYEE_USER)
		self.assertIsNone(shift.request_options()["approver"])

	def test_current_shift_falls_back_to_default_shift(self):
		frappe.set_user(MANAGER_USER)  # salim has no assignment
		self.assertIsNone(shift.request_options()["current_shift"])
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["manager"], "default_shift", EVENING_SHIFT)
		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			shift.request_options()["current_shift"],
			{"name": EVENING_SHIFT, "start": "17:00", "end": "23:00"},
		)

	def test_current_shift_prefers_the_latest_assignment_covering_today(self):
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Shift Assignment",
				"employee": self.seed["employee"],
				"company": self.seed["company"],
				"shift_type": EVENING_SHIFT,
				"start_date": nowdate(),
				"end_date": nowdate(),
				"status": "Active",
			}
		).insert(ignore_permissions=True)
		doc.submit()
		try:
			frappe.set_user(EMPLOYEE_USER)
			self.assertEqual(shift.request_options()["current_shift"]["name"], EVENING_SHIFT)
		finally:
			frappe.set_user("Administrator")
			doc.cancel()
			frappe.delete_doc("Shift Assignment", doc.name, force=1)

	# --- create

	def test_create_routes_to_salim(self):
		result = shift.request_create(EVENING_SHIFT, self._day(0), self._day(1))
		name = result["name"]
		self.assertEqual(result, {"name": name, "status": "Open"})
		frappe.set_user("Administrator")
		row = frappe.db.get_value(DOCTYPE, name, ["approver", "status", "employee", "company"], as_dict=True)
		self.assertEqual(
			(row.approver, row.status, row.employee, row.company),
			(MANAGER_USER, "Draft", self.seed["employee"], self.seed["company"]),
		)
		frappe.set_user(EMPLOYEE_USER)
		detail = requests.get("shift", name)
		self.assertEqual(set(detail), DETAIL_KEYS)
		self.assertEqual(detail["status"], "Open")
		self.assertEqual(detail["approver"], {"user": MANAGER_USER, "full_name": "Salim Al-Harthy"})
		self.assertEqual(
			(detail["kind"], detail["title"], detail["shift_type"]), ("shift", EVENING_SHIFT, EVENING_SHIFT)
		)
		self.assertEqual((detail["shift_start"], detail["shift_end"]), ("17:00", "23:00"))
		self.assertEqual((detail["from_date"], detail["to_date"]), (self._day(0), self._day(1)))
		self.assertEqual(detail["posting_date"], str(getdate(frappe.db.get_value(DOCTYPE, name, "creation"))))
		self.assertIsNone(detail["days"])
		self.assertIs(detail["can_withdraw"], False)
		self.assertIs(detail["withdraw_removes"], False)
		self.assertEqual([e["action"] for e in detail["timeline"]], ["Request created"])
		frappe.set_user("Administrator")
		messages = frappe.get_all(
			"PWA Notification",
			{"reference_document_type": DOCTYPE, "reference_document_name": name, "to_user": MANAGER_USER},
			pluck="message",
		)
		self.assertEqual(len(messages), 1)
		self.assertIn("raised a new", messages[0])

	def test_get_access(self):
		name = self._create()
		for user in (MANAGER_USER, HR_USER):  # the approver, and HR
			frappe.set_user(user)
			self.assertEqual(requests.get("shift", name)["name"], name)
		frappe.set_user(OTHER_APPROVER)  # a leave approver, not a shift approver of fatma's
		with self.assertRaises(frappe.PermissionError):
			requests.get("shift", name)

	def test_create_open_ended(self):
		name = self._create(0, until=None)
		rows = requests.mine(kind="shift")
		self.assertEqual([r["name"] for r in rows], [name])
		self.assertEqual(set(rows[0]), SUMMARY_KEYS)
		self.assertIsNone(rows[0]["to_date"])
		self.assertIsNone(rows[0]["days"])
		self.assertEqual(
			(rows[0]["kind"], rows[0]["title"], rows[0]["status"]), ("shift", EVENING_SHIFT, "Open")
		)
		detail = requests.get("shift", name)
		self.assertIsNone(detail["to_date"])
		self.assertIsNone(detail["days"])
		# An empty to_date is open-ended too.
		frappe.set_user("Administrator")
		clean_shift_requests([self.seed["employee"]])
		frappe.set_user(EMPLOYEE_USER)
		name = shift.request_create(EVENING_SHIFT, self._day(0), "")["name"]
		self.assertIsNone(frappe.db.get_value(DOCTYPE, name, "to_date"))

	def test_create_without_approver(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["employee"], "shift_request_approver", None)
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.ValidationError, NO_APPROVER):
			self._create()
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "لم يتم تعيين معتمد لطلبات الوردية لك"):
			self._create()
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))

	def test_create_input_checks(self):
		day = self._day(0)
		cases = (
			(("HR API No Such Shift", day), "Shift type HR API No Such Shift does not exist."),
			(("", day), "Shift type is required."),
			((EVENING_SHIFT, ""), "From date is required."),
			((EVENING_SHIFT, "0000-00-00"), "Invalid date."),
			((EVENING_SHIFT, day, "0001-01-01"), "Invalid date."),
			((EVENING_SHIFT, day, "tomorrow"), "Invalid date."),
			((EVENING_SHIFT, self._day(1), day), "To date cannot be before from date"),
		)
		for args, message in cases:
			with self.subTest(args=args):
				with self.assertRaises(frappe.ValidationError) as ctx:
					shift.request_create(*args)
				self.assertIn(message, str(ctx.exception))
		frappe.local.lang = "ar"
		for args, message in (
			(("HR API No Such Shift", day), "نوع الوردية HR API No Such Shift غير موجود."),
			((EVENING_SHIFT, ""), "تاريخ البداية مطلوب."),
		):
			with self.assertRaises(frappe.ValidationError) as ctx:
				shift.request_create(*args)
			self.assertIn(message, str(ctx.exception))
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))

	def test_create_overlapping(self):
		self._create(0, until=2)
		with self.assertRaises(OverlappingShiftRequestError):
			self._create(1)
		with self.assertRaises(OverlappingShiftRequestError):
			self._create(-3, until=None)  # open-ended, so it reaches the first one
		frappe.local.lang = "ar"
		with self.assertRaises(OverlappingShiftRequestError) as ctx:
			self._create(2)
		self.assertIn("يتداخل مع هذه الفترة", str(ctx.exception))
		frappe.local.lang = "en"
		self._create(3)  # the next day is free

	def test_create_default_shift(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["employee"], "default_shift", EVENING_SHIFT)
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._create()
		self.assertIn("You can not request for your Default Shift", str(ctx.exception))
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._create()
		self.assertIn("لا يمكنك طلب ورديتك الافتراضية", str(ctx.exception))

	# --- status, list and timeline

	def _decide_as_admin(self, name, status):
		"""As Administrator, like an approver's desk decision: set the status, then submit. The
		Version rows feed the timeline (frappe skips them under tests unless asked)."""
		frappe.set_user("Administrator")
		doc = frappe.get_doc(DOCTYPE, name)
		doc.status = status
		doc.save(ignore_version=False)
		doc.docstatus = 1
		doc.save(ignore_version=False)

	def test_mine_status_mapping(self):
		open_ = self._create(0)
		approved = self._create(2)
		rejected = self._create(4)
		cancelled = self._create(6)
		self._decide_as_admin(approved, "Approved")
		self._decide_as_admin(rejected, "Rejected")
		self._decide_as_admin(cancelled, "Approved")
		doc = frappe.get_doc(DOCTYPE, cancelled)
		doc.docstatus = 2
		doc.save(ignore_version=False)
		self.assertFalse(frappe.db.exists("Shift Assignment", {"shift_request": cancelled, "docstatus": 1}))
		frappe.set_user(EMPLOYEE_USER)
		statuses = {r["name"]: r["status"] for r in requests.mine(kind="shift")}
		self.assertEqual(
			statuses, {open_: "Open", approved: "Approved", rejected: "Rejected", cancelled: "Cancelled"}
		)
		for status, name in (
			("Open", open_),
			("Approved", approved),
			("Rejected", rejected),
			("Cancelled", cancelled),
		):
			with self.subTest(status=status):
				self.assertEqual([r["name"] for r in requests.mine(kind="shift", status=status)], [name])
		self.assertEqual(
			[e["action"] for e in requests.get("shift", approved)["timeline"]],
			["Request created", "Request approved"],
		)
		self.assertEqual(
			[e["action"] for e in requests.get("shift", rejected)["timeline"]],
			["Request created", "Request rejected"],
		)
		self.assertEqual(
			[e["action"] for e in requests.get("shift", cancelled)["timeline"]],
			["Request created", "Request approved", "Request cancelled"],
		)

	def test_only_a_draft_with_status_draft_is_open(self):
		"""One rule for open (queue, count, act, the Open filter, re-routing): docstatus 0 and status
		Draft. A draft whose status was set in desk but not submitted shows that status."""
		kind = get_kind("shift")
		row = frappe._dict(docstatus=0, status="Draft")
		self.assertEqual(kind.status(row), "Open")
		self.assertTrue(kind.is_open(row))
		self.assertEqual(kind.status_filters("Open"), approvers.SHIFT_ROUTING.open_filters)
		for status in ("Approved", "Rejected"):
			row = frappe._dict(docstatus=0, status=status)
			self.assertEqual(kind.status(row), status)
			self.assertFalse(kind.is_open(row))
		self.assertFalse(kind.is_open(frappe._dict(docstatus=1, status="Approved")))
		self.assertEqual(kind.status(frappe._dict(docstatus=2, status="Approved")), "Cancelled")
		with patch.object(type(kind), "workflow_state_field", return_value="workflow_state"):
			row = frappe._dict(docstatus=0, status="Draft", workflow_state="Pending")
			self.assertEqual(kind.status(row), "Pending")
			self.assertEqual(kind.status(frappe._dict(row, docstatus=1, status="Rejected")), "Rejected")
			self.assertEqual(kind.summary_query_fields()[-1], "workflow_state")
		with patch.object(type(kind), "workflow_state_field", return_value="status"):
			self.assertEqual(kind.status(frappe._dict(docstatus=0, status="Draft")), "Open")

	# --- withdraw

	def test_withdraw_not_supported(self):
		name = self._create()
		with self.assertRaisesRegex(frappe.ValidationError, NO_WITHDRAW):
			requests.withdraw("shift", name)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "لا يمكن سحب طلب الوردية"):
			requests.withdraw("shift", name)
		frappe.set_user("Administrator")
		self.assertEqual((self._status(name), frappe.db.get_value(DOCTYPE, name, "docstatus")), ("Draft", 0))

	# --- the status guard (D5)

	def test_employee_cannot_approve_own_via_save(self):
		name = self._create()
		doc = frappe.get_doc(DOCTYPE, name)
		doc.status = "Approved"
		with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
			doc.save()
		frappe.local.lang = "ar"
		doc = frappe.get_doc(DOCTYPE, name)
		doc.status = "Rejected"
		with self.assertRaisesRegex(frappe.ValidationError, "يمكن للمعتمد فقط تغيير حالة طلب الوردية."):
			doc.save()
		frappe.local.lang = "en"
		# Other edits of the draft are not the guard's business.
		doc = frappe.get_doc(DOCTYPE, name)
		doc.to_date = self._day(1)
		doc.save()
		frappe.set_user("Administrator")
		self.assertEqual(self._status(name), "Draft")

	def _rest(self, handler, *args, data=None):
		"""A /api/resource handler (frappe.api.v1), fed the way a REST request feeds it."""
		saved = frappe.local.form_dict
		frappe.local.form_dict = frappe._dict(data=json.dumps(data or {}))
		try:
			return handler(*args)
		finally:
			frappe.local.form_dict = saved

	def test_status_guard_covers_every_write_path(self):
		"""Every path that writes a stored document saves it, so validate (and the guard) runs."""
		name = self._create()
		importer = _importer()
		paths = {
			"rest update": lambda: self._rest(rest.update_doc, DOCTYPE, name, data={"status": "Approved"}),
			"client.set_value": lambda: frappe.client.set_value(DOCTYPE, name, "status", "Approved"),
			"client.save": lambda: frappe.client.save(
				dict(frappe.get_doc(DOCTYPE, name).as_dict(), status="Approved")
			),
			"data import": lambda: Importer.update_record(importer, {"name": name, "status": "Approved"}),
		}
		for label, write in paths.items():
			with self.subTest(label):
				frappe.set_user(EMPLOYEE_USER)
				with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
					write()
				frappe.set_user("Administrator")
				self.assertEqual(self._status(name), "Draft")
		# The desk's bulk update logs a failure and rolls back instead of raising, and commits each
		# success: both are stubbed, so the test's data stays in its own transaction.
		frappe.set_user(EMPLOYEE_USER)
		logged = []
		with (
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
			patch.object(
				frappe, "log_error", side_effect=lambda *a, **k: logged.append(frappe.get_traceback())
			),
		):
			failed = bulk_update._bulk_action(DOCTYPE, [name], "update", {"status": "Approved"})
		self.assertEqual(failed, [name])
		self.assertIn(STATUS_GUARD, logged[0])
		frappe.set_user("Administrator")
		self.assertEqual(self._status(name), "Draft")
		# frappe.client.bulk_update reports failures instead of raising.
		frappe.set_user(EMPLOYEE_USER)
		result = frappe.client.bulk_update(
			json.dumps([{"doctype": DOCTYPE, "docname": name, "status": "Approved"}])
		)
		self.assertEqual(len(result["failed_docs"]), 1)
		self.assertIn(STATUS_GUARD, result["failed_docs"][0]["exc"])
		frappe.set_user("Administrator")
		self.assertEqual(self._status(name), "Draft")

	def test_employee_cannot_insert_approved(self):
		base = {
			"doctype": DOCTYPE,
			"employee": self.seed["employee"],
			"company": self.seed["company"],
			"shift_type": EVENING_SHIFT,
			"from_date": self._day(0),
			"approver": MANAGER_USER,
		}
		importer = _importer()
		for status in ("Approved", "Rejected"):
			paths = {
				"insert": lambda: frappe.get_doc(dict(base, status=status)).insert(),
				"client.insert": lambda: frappe.client.insert(dict(base, status=status)),
				"rest create": lambda: self._rest(rest.create_doc, DOCTYPE, data=dict(base, status=status)),
				"data import": lambda: Importer.insert_record(importer, frappe._dict(base, status=status)),
			}
			for label, write in paths.items():
				with self.subTest(status=status, path=label):
					frappe.set_user(EMPLOYEE_USER)
					with self.assertRaisesRegex(frappe.ValidationError, NEW_NOT_DRAFT):
						write()
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "يجب أن يكون طلب الوردية الجديد مسودة."):
			frappe.get_doc(dict(base, status="Approved")).insert()
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))

	def _set_status_as(self, user, name, status):
		frappe.set_user(user)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.status = status
		# What frappe would let the user write is not the guard's question (an approver gets a
		# read + submit share from HRMS; the decision endpoint saves with ignore_permissions).
		doc.flags.ignore_permissions = True
		doc.save()

	def test_legitimate_approver_status_change_passes_guard(self):
		name = self._create()
		self._set_status_as(MANAGER_USER, name, "Approved")
		frappe.set_user("Administrator")
		self.assertEqual(self._status(name), "Approved")
		self._set_status_as(HR_USER, name, "Rejected")  # HR: a privileged role
		frappe.set_user("Administrator")
		self.assertEqual(self._status(name), "Rejected")
		with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
			self._set_status_as(OTHER_APPROVER, name, "Approved")  # not fatma's shift approver

	def test_approver_cannot_change_own_request_status(self):
		"""salim as his own shift approver (D5: not the applicant)."""
		frappe.set_user("Administrator")
		# Routed to himself as a request filed before Plan 4 I2 (or routed so by HR) would be: filed
		# while huda approves for him, then the routing moved to salim.
		frappe.db.set_value("Employee", self.seed["manager"], "shift_request_approver", HR_USER)
		name = self._create(user=MANAGER_USER)
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["manager"], "shift_request_approver", MANAGER_USER)
		frappe.db.set_value(DOCTYPE, name, "approver", MANAGER_USER)
		self.assertIn(MANAGER_USER, approvers.legitimate_shift_approvers(self.seed["manager"]))
		with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
			self._set_status_as(MANAGER_USER, name, "Approved")

	# --- legitimate approvers (D4)

	def test_department_parent_approver_not_legitimate(self):
		parent = self._department("HR API Shift Parent", [OTHER_APPROVER])
		child = self._department("HR API Shift Child", parent=parent)
		frappe.db.set_value("Employee", self.seed["employee"], "department", child)
		employee = self.seed["employee"]
		self.assertEqual(approvers.legitimate_shift_approvers(employee), {MANAGER_USER})
		name = self._create()
		frappe.set_user("Administrator")
		row = frappe._dict(employee=employee, approver=OTHER_APPROVER)
		self.assertFalse(approvers.can_decide_shift(OTHER_APPROVER, row))
		self.assertFalse(approvers.can_decide_shift(OTHER_APPROVER, frappe._dict(row, approver=MANAGER_USER)))
		frappe.set_user(OTHER_APPROVER)
		with self.assertRaises(frappe.PermissionError):
			requests.get("shift", name)
		with self.assertRaisesRegex(frappe.ValidationError, STATUS_GUARD):
			self._set_status_as(OTHER_APPROVER, name, "Approved")
		# The employee's own department's row does count.
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", employee, "department", parent)
		self.assertEqual(approvers.legitimate_shift_approvers(employee), {MANAGER_USER, OTHER_APPROVER})
		self.assertTrue(approvers.can_decide_shift(OTHER_APPROVER, frappe._dict(row, approver=MANAGER_USER)))

	def test_can_decide_shift(self):
		employee = self.seed["employee"]
		routed = frappe._dict(employee=employee, approver=MANAGER_USER)
		self.assertTrue(approvers.can_decide_shift(MANAGER_USER, routed))
		self.assertTrue(approvers.can_decide_shift(HR_USER, frappe._dict(routed, approver=OTHER_APPROVER)))
		# Routed outside the legitimate approvers (a forged or stale `approver`): nobody but HR.
		self.assertFalse(
			approvers.can_decide_shift(MANAGER_USER, frappe._dict(routed, approver=OTHER_APPROVER))
		)
		cache = {}
		self.assertTrue(approvers.can_decide_shift(MANAGER_USER, routed, cache))
		self.assertEqual(cache, {employee: {MANAGER_USER}})
		self.assertEqual(approvers.legitimate_shift_approvers(None), set())


class TestShiftRerouting(ShiftTestCase):
	"""When HR changes who approves an employee's shift requests, open drafts follow (as leave)."""

	def _as_hr(self, doctype, name, change):
		frappe.set_user(HR_MANAGER)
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

	def test_employee_approver_change_moves_open_draft(self):
		name = self._create(0)
		decided = self._create(2)
		frappe.set_user("Administrator")
		doc = frappe.get_doc(DOCTYPE, decided)
		doc.status = "Rejected"
		doc.submit()
		self._as_hr(
			"Employee", self.seed["employee"], lambda d: d.set("shift_request_approver", OTHER_APPROVER)
		)

		self.assertEqual(self._approver(name), OTHER_APPROVER)
		self.assertEqual(self._approver(decided), MANAGER_USER)  # decided requests stay as they were
		self.assertEqual(self._rerouted_comments(name), [HR_MANAGER])
		self.assertEqual(self._rerouted_comments(decided), [])
		self.assertNotIn(MANAGER_USER, self._shared_with(name))  # HRMS unshares the old approver
		self.assertIn(OTHER_APPROVER, self._shared_with(name))

		frappe.set_user(OTHER_APPROVER)
		self.assertEqual(requests.get("shift", name)["approver"]["user"], OTHER_APPROVER)
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.PermissionError):
			requests.get("shift", name)

		frappe.set_user(EMPLOYEE_USER)
		detail = requests.get("shift", name)
		self.assertEqual(detail["approver"]["user"], OTHER_APPROVER)
		self.assertIn(REROUTED, [t["action"] for t in detail["timeline"]])
		frappe.local.lang = "ar"
		actions = [t["action"] for t in requests.get("shift", name)["timeline"]]
		self.assertIn("أُعيد توجيه الطلب إلى معتمد الورديات الحالي للموظف", actions)

	def test_reroute_notifies_the_new_approver(self):
		"""As HRMS tells the approver of a new request (PWANotificationsMixin.notify_approver), which
		it does only after_insert."""
		name = self._create(0)
		self._as_hr(
			"Employee", self.seed["employee"], lambda d: d.set("shift_request_approver", OTHER_APPROVER)
		)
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
					f"<strong>Fatma Al-Balushi</strong> raised a new <strong>Shift Request</strong> "
					f"for approval: {name}",
				)
			],
		)

	def test_leave_routing_change_leaves_shift_drafts_alone(self):
		name = self._create()
		frappe.set_user("Administrator")
		frappe.db.set_value(DOCTYPE, name, "approver", OTHER_APPROVER)  # misrouted
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("leave_approver", OTHER_APPROVER))
		self.assertEqual(self._approver(name), OTHER_APPROVER)
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("cell_number", "+968 9000 0002"))
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_department_approver_change_moves_open_draft(self):
		dept = self._department("HR API Shift Dept", [MANAGER_USER])
		frappe.db.set_value(
			"Employee", self.seed["employee"], {"department": dept, "shift_request_approver": None}
		)
		name = self._create()
		self.assertEqual(self._approver(name), MANAGER_USER)  # the department's first approver
		self._as_hr(
			"Department", dept, lambda d: d.set("shift_request_approver", [{"approver": OTHER_APPROVER}])
		)
		self.assertEqual(self._approver(name), OTHER_APPROVER)
		self.assertEqual(self._rerouted_comments(name), [HR_MANAGER])

	def test_department_approver_row_deleted_on_its_own(self):
		dept = self._department("HR API Shift Dept", [MANAGER_USER, OTHER_APPROVER])
		frappe.db.set_value(
			"Employee", self.seed["employee"], {"department": dept, "shift_request_approver": None}
		)
		name = self._create()
		self.assertEqual(self._approver(name), MANAGER_USER)
		row = frappe.db.get_value("Department Approver", {"parent": dept, "approver": MANAGER_USER})
		frappe.set_user(HR_MANAGER)
		frappe.client.delete("Department Approver", row)
		frappe.set_user("Administrator")
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_employee_department_move_moves_open_draft(self):
		old = self._department("HR API Shift Old", [MANAGER_USER])
		new = self._department("HR API Shift New", [OTHER_APPROVER])
		frappe.db.set_value(
			"Employee", self.seed["employee"], {"department": old, "shift_request_approver": None}
		)
		name = self._create()
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("department", new))
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_merge_moves_drafts_of_moved_employees(self):
		dept = self._department("HR API Shift Dept", [MANAGER_USER])
		target = self._department("HR API Shift Target", [OTHER_APPROVER])
		frappe.db.set_value(
			"Employee", self.seed["employee"], {"department": dept, "shift_request_approver": None}
		)
		name = self._create()
		frappe.set_user(HR_MANAGER)
		frappe.rename_doc("Department", dept, target, merge=True, rebuild_search=False, show_alert=False)
		frappe.set_user("Administrator")
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_no_legitimate_approver_left_keeps_the_draft(self):
		name = self._create()
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("shift_request_approver", None))
		self.assertEqual(self._approver(name), MANAGER_USER)
		self.assertEqual(self._rerouted_comments(name), [])
		frappe.set_user(HR_MANAGER)
		audit = {r["name"]: r for r in approvers.audit_shift_routing()}
		self.assertTrue(audit[name]["misrouted"])  # HR finds it

	def test_rerouting_needs_a_privileged_context(self):
		name = self._create()
		frappe.set_user("Administrator")
		frappe.db.set_value(DOCTYPE, name, "approver", OTHER_APPROVER)  # misrouted
		for user in (EMPLOYEE_USER, MANAGER_USER):
			frappe.set_user(user)
			self.assertEqual(
				approvers.reroute_open_shift([self.seed["employee"]]), {"moved": [], "failed": []}
			)
		frappe.set_user(HR_MANAGER)
		self.assertEqual(
			approvers.reroute_open_shift([self.seed["employee"]]), {"moved": [name], "failed": []}
		)
		self.assertEqual(self._approver(name), MANAGER_USER)

	def test_one_draft_that_cannot_be_saved_does_not_fail_hrs_save(self):
		good = self._create(0)
		bad = self._create(2)
		frappe.set_user("Administrator")
		# Old data a migration left behind: the save now fails frappe's link check.
		frappe.db.set_value(DOCTYPE, bad, "shift_type", "HR API Missing Shift Type")
		frappe.clear_messages()
		self._as_hr(
			"Employee", self.seed["employee"], lambda d: d.set("shift_request_approver", OTHER_APPROVER)
		)
		self.assertEqual(
			frappe.db.get_value("Employee", self.seed["employee"], "shift_request_approver"), OTHER_APPROVER
		)
		self.assertEqual(self._approver(good), OTHER_APPROVER)
		self.assertEqual(self._approver(bad), MANAGER_USER)  # rolled back to its savepoint
		self.assertEqual(self._rerouted_comments(bad), [])
		self.assertTrue(frappe.db.exists("Error Log", {"reference_doctype": DOCTYPE, "reference_name": bad}))
		messages = [json.loads(m) if isinstance(m, str) else m for m in frappe.local.message_log]
		notes = [m for m in messages if m.get("title") == "Some shift requests were not re-routed"]
		self.assertEqual(len(notes), 1, messages)
		self.assertEqual(notes[0].get("indicator"), "orange")
		self.assertIn(bad, notes[0]["message"])
		self.assertNotIn(good, notes[0]["message"])
		self.assertNotIn("HR API Missing Shift Type", json.dumps(messages))
		self.assertFalse([m for m in messages if m.get("indicator") == "red" or m.get("raise_exception")])

	def test_patch_moves_existing_orphans_once(self):
		"""Drafts orphaned before re-routing existed: moved once, open-ended ones included; long-ended
		ones are left for the audit; one that cannot be saved is isolated."""
		from future.patches.mobile import reroute_orphaned_shift_requests as patch_module

		dated, open_ended, bad, ended = (
			self._create(0),
			self._create(2, until=None),
			self._create(-10),
			self._create(-12),
		)
		frappe.set_user("Administrator")
		long_ago = add_days(nowdate(), -(patch_module.ENDED_DAYS_AGO + 30))
		frappe.db.set_value(DOCTYPE, ended, {"from_date": long_ago, "to_date": long_ago})
		frappe.db.set_value(DOCTYPE, bad, "shift_type", "HR API Missing Shift Type")
		for name in (dated, open_ended, bad, ended):
			frappe.db.set_value(DOCTYPE, name, "approver", OTHER_APPROVER)  # orphaned
		frappe.set_user(EMPLOYEE_USER)  # in_patch is the privileged context, whoever runs it
		frappe.flags.in_patch = True
		try:
			patch_module.execute()
			patch_module.execute()  # idempotent
		finally:
			frappe.flags.in_patch = False
		frappe.set_user("Administrator")
		self.assertEqual(self._approver(dated), MANAGER_USER)
		self.assertEqual(self._approver(open_ended), MANAGER_USER)
		self.assertEqual(len(self._rerouted_comments(dated)), 1)
		self.assertEqual(self._approver(bad), OTHER_APPROVER)
		self.assertTrue(frappe.db.exists("Error Log", {"reference_doctype": DOCTYPE, "reference_name": bad}))
		self.assertEqual(self._approver(ended), OTHER_APPROVER)
		self.assertEqual(self._rerouted_comments(ended), [])
		frappe.set_user(HR_MANAGER)
		audit = {r["name"]: r for r in approvers.audit_shift_routing()}
		self.assertTrue(audit[ended]["misrouted"])
		self.assertTrue(audit[bad]["misrouted"])
		self.assertNotIn(dated, audit)
		self.assertNotIn(open_ended, audit)

	def test_patch_not_run_on_migrate(self):
		"""Edfuture: it rewrites live drafts' approvers and emails them, so it is run by hand only."""
		patches = frappe.get_file_items(frappe.get_app_path("future", "patches.txt"))
		self.assertNotIn("future.patches.mobile.reroute_orphaned_shift_requests", patches)

	# --- audit

	def test_audit_lists_misrouted_and_foreign_shares(self):
		good = self._create(0)
		misrouted = self._create(2)
		shared = self._create(4)
		decided = self._create(6)
		frappe.set_user("Administrator")
		frappe.db.set_value(DOCTYPE, misrouted, "approver", OTHER_APPROVER)
		frappe.share.add_docshare(
			DOCTYPE, shared, OTHER_APPROVER, submit=1, flags={"ignore_share_permission": True}
		)
		frappe.db.set_value(
			DOCTYPE, decided, {"approver": OTHER_APPROVER, "docstatus": 1, "status": "Rejected"}
		)
		frappe.set_user(HR_MANAGER)
		rows = {r["name"]: r for r in approvers.audit_shift_routing()}
		self.assertNotIn(good, rows)
		self.assertEqual(set(rows), {misrouted, shared})
		self.assertEqual(
			set(rows[misrouted]),
			{
				"name",
				"employee",
				"employee_name",
				"approver",
				"legitimate_approvers",
				"misrouted",
				"self_routed",
				"foreign_shares",
			},
		)
		self.assertIs(rows[misrouted]["misrouted"], True)
		self.assertEqual(rows[misrouted]["approver"], OTHER_APPROVER)
		self.assertEqual(rows[misrouted]["legitimate_approvers"], [MANAGER_USER])
		self.assertIs(rows[shared]["misrouted"], False)
		self.assertEqual(rows[shared]["foreign_shares"], [OTHER_APPROVER])

	def test_audit_is_for_hr_and_system_managers_only(self):
		self.assertIn(approvers.audit_shift_routing, frappe.whitelisted)
		for user in (EMPLOYEE_USER, OTHER_APPROVER):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				approvers.audit_shift_routing()
		frappe.set_user(HR_MANAGER)
		self.assertEqual(approvers.audit_shift_routing(), [])


class TestRequestEmployeeGuard(ShiftTestCase):
	"""A request's employee is fixed once it exists, outside HR (one guard on every request
	doctype). Saves below use ignore_permissions to stand for a site without Employee User
	Permissions: on the seeded site frappe's own User Permission check refuses first."""

	def _clean(self):
		super()._clean()
		clean_requests(self.employees)
		for name in frappe.get_all("Leave Application", {"employee": ("in", self.employees)}, pluck="name"):
			for doctype, field in (
				("Comment", "reference_name"),
				("Version", "docname"),
				("DocShare", "share_name"),
				("PWA Notification", "reference_document_name"),
				("Notification Log", "document_name"),
			):
				frappe.db.delete(doctype, {field: name})
			frappe.db.delete("Leave Application", name)

	def _requests(self):
		"""One draft of fatma's of each request doctype."""
		frappe.set_user(EMPLOYEE_USER)
		return {
			"Leave Application": leave.apply(LWP, self._day(0), self._day(0))["name"],
			"Attendance Request": attendance.request_create(
				self._day(1), self._day(1), "Official Meeting / Client Visit"
			)["name"],
			DOCTYPE: self._create(2),
		}

	def _move(self, user, doctype, name, employee, **values):
		frappe.set_user(user)
		doc = frappe.get_doc(doctype, name)
		doc.update({"employee": employee, **values})
		doc.flags.ignore_permissions = True
		doc.save()

	def test_hooks_registered_before_validate(self):
		# Task 6: the approval chain starts a new leave / attendance request after the employee guard.
		chain_start = ["future.mobile.connect.chain.start"]
		for doctype, after in (
			("Leave Application", chain_start),
			("Attendance Request", chain_start),
			(DOCTYPE, []),
		):
			with self.subTest(doctype):
				events = frappe.get_hooks("doc_events")[doctype]
				self.assertEqual(
					events["before_validate"],
					["future.mobile.utils.approvers.guard_request_employee", *after],
				)

	def test_two_step_status_forgery_refused(self):
		"""fatma approves her colleague salim's shift requests. Step 1 would move her own draft to
		salim with status Approved (legitimate for salim's request); step 2 would move it back."""
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["manager"], "shift_request_approver", EMPLOYEE_USER)
		self.assertIn(EMPLOYEE_USER, approvers.legitimate_shift_approvers(self.seed["manager"]))
		name = self._create()
		with self.assertRaisesRegex(frappe.ValidationError, EMPLOYEE_FIXED):
			self._move(EMPLOYEE_USER, DOCTYPE, name, self.seed["manager"], status="Approved")
		# Even if step 1 had happened (data from before the guard), step 2 is refused too.
		frappe.set_user("Administrator")
		frappe.db.set_value(DOCTYPE, name, {"employee": self.seed["manager"], "status": "Approved"})
		with self.assertRaisesRegex(frappe.ValidationError, EMPLOYEE_FIXED):
			self._move(EMPLOYEE_USER, DOCTYPE, name, self.seed["employee"])
		frappe.set_user("Administrator")
		self.assertFalse(
			frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"], "status": ("!=", "Draft")})
		)
		# The seeded site: frappe's Employee User Permission refuses step 1 on its own.
		frappe.db.set_value(DOCTYPE, name, {"employee": self.seed["employee"], "status": "Draft"})
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.employee = self.seed["manager"]
		with self.assertRaises(frappe.PermissionError):
			doc.save()

	def test_two_step_leave_approver_forgery_refused(self):
		"""Plan 2's leave guard judges leave_approver against the current employee: step 1 (fatma's
		draft moved to salim, routed to salim's approver) would pass it, and step 2 (back to fatma)
		would not re-check the unchanged approver."""
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["manager"], "leave_approver", OTHER_APPROVER)
		name = self._requests()["Leave Application"]
		with self.assertRaisesRegex(frappe.ValidationError, EMPLOYEE_FIXED):
			self._move(
				EMPLOYEE_USER, "Leave Application", name, self.seed["manager"], leave_approver=OTHER_APPROVER
			)
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value("Leave Application", name, ["employee", "leave_approver"]),
			(self.seed["employee"], MANAGER_USER),
		)

	def test_employee_change_refused_on_every_request_doctype(self):
		for doctype, name in self._requests().items():
			for user in (EMPLOYEE_USER, MANAGER_USER):  # the applicant, and an approver
				with self.subTest(doctype=doctype, user=user):
					with self.assertRaisesRegex(frappe.ValidationError, EMPLOYEE_FIXED):
						self._move(user, doctype, name, self.seed["hr_employee"])
					frappe.set_user("Administrator")
					self.assertEqual(frappe.db.get_value(doctype, name, "employee"), self.seed["employee"])
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "لا يمكنك تغيير موظف الطلب."):
			self._move(EMPLOYEE_USER, DOCTYPE, name, self.seed["hr_employee"])

	def test_other_edits_and_new_requests_unaffected(self):
		names = self._requests()  # inserts pass
		self._move(EMPLOYEE_USER, DOCTYPE, names[DOCTYPE], self.seed["employee"], to_date=self._day(3))
		frappe.set_user("Administrator")
		self.assertEqual(str(frappe.db.get_value(DOCTYPE, names[DOCTYPE], "to_date")), self._day(3))

	def test_hr_and_administrator_may_change_it(self):
		frappe.set_user("Administrator")
		# What HRMS itself checks for salim's requests: an approver of his own for each.
		frappe.db.set_value(
			"Employee",
			self.seed["manager"],
			{"leave_approver": MANAGER_USER, "shift_request_approver": MANAGER_USER},
		)
		for doctype, name in self._requests().items():
			for user, employee in (
				(HR_MANAGER, self.seed["manager"]),
				("Administrator", self.seed["employee"]),
			):
				with self.subTest(doctype=doctype, user=user):
					self._move(user, doctype, name, employee)
					frappe.set_user("Administrator")
					self.assertEqual(frappe.db.get_value(doctype, name, "employee"), employee)
