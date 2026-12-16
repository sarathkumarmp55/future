from unittest.mock import patch

import frappe
from frappe.model.delete_doc import delete_dynamic_links
from frappe.model.document import Document
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, nowdate
from hrms.hr.doctype.attendance_request.attendance_request import OverlappingAttendanceRequestError

from future.mobile import custom_fields
from future.mobile.api.v1 import approvals, attendance, requests
from future.mobile.kinds import KINDS, get_kind
from future.mobile.tests.seed import EMPLOYEE_USER, HR_USER, MANAGER_USER, run
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_leave import _free_week

DOCTYPE = "Attendance Request"
ON_DUTY = "On Duty"  # what HRMS holds as the reason of every request made in the app
MEETING = "Official Meeting / Client Visit"  # a reason that does not count toward the monthly limit
GUARD = "Only HR can reject attendance requests."
SYSTEM_MANAGER = "sysmgr.t4@alnoor.test"
NOTHING = "Nothing to request: every day in this range is a holiday, on leave or already marked that way."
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
DETAIL_KEYS = {
	"name",
	"kind",
	"title",
	"employee",
	"employee_name",
	"attendance_reason",
	"regularisation_reason",
	"missed_punch",
	"from_date",
	"to_date",
	"half_day",
	"half_day_date",
	"include_holidays",
	"shift",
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


def clean_requests(employees) -> None:
	"""Cancel, then delete, the employees' Attendance Requests with the Attendance they created and
	whatever references them (also what frappe's delete leaves behind)."""
	for name in frappe.get_all(DOCTYPE, {"employee": ("in", employees), "docstatus": 1}, pluck="name"):
		frappe.get_doc(DOCTYPE, name).cancel()
	for name in frappe.get_all(DOCTYPE, {"employee": ("in", employees)}, pluck="name"):
		frappe.db.delete("Attendance", {"attendance_request": name})
		for doctype, field in (
			("Comment", "reference_name"),
			("Version", "docname"),
			("PWA Notification", "reference_document_name"),
		):
			frappe.db.delete(doctype, {field: name})
		frappe.db.delete(DOCTYPE, name)
	# What frappe's delete left of these employees' requests (withdrawn ones are gone, so they are
	# found by the employee in the stored copy), and nothing of anyone else's.
	deleted = frappe.qb.DocType("Deleted Document")
	condition = deleted.deleted_doctype == DOCTYPE
	matches = None
	for employee in employees:
		match = deleted.data.like(f'%"employee": "{employee}"%')
		matches = match if matches is None else matches | match
	rows = (
		frappe.qb.from_(deleted)
		.select(deleted.name, deleted.deleted_name)
		.where(condition & matches)
		.run(as_dict=True)
	)
	for row in rows:
		frappe.db.delete(
			"Comment",
			{"reference_doctype": DOCTYPE, "reference_name": row.deleted_name, "comment_type": "Deleted"},
		)
		frappe.db.delete("Deleted Document", row.name)


def _created_on(name) -> str:
	"""The day the request was created, as stored: what posting_date shows, midnight-safe."""
	return str(getdate(frappe.db.get_value(DOCTYPE, name, "creation")))


class TestAttendanceRequests(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)
		cls.friday = add_days(cls.monday, 4)  # a weekly off (Fri/Sat) on the seeded holiday list

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		self._clean()

	def _clean(self):
		clean_requests([self.seed["employee"], self.seed["manager"], self.seed["hr_employee"]])

	def _day(self, offset=0) -> str:
		return str(add_days(self.monday, offset))

	def _create(self, offset=0, until=None, reason=MEETING, **kwargs) -> str:
		frappe.set_user(EMPLOYEE_USER)
		to = offset if until is None else until
		return attendance.request_create(self._day(offset), self._day(to), reason, **kwargs)["name"]

	def _submit(self, name):
		"""As Administrator, like HR's desk submit; the Version row feeds the timeline (frappe skips
		Version rows under tests unless asked)."""
		frappe.set_user("Administrator")
		doc = frappe.get_doc(DOCTYPE, name)
		doc.docstatus = 1
		doc.save(ignore_version=False)
		return doc

	def _cancel(self, name):
		frappe.set_user("Administrator")
		doc = frappe.get_doc(DOCTYPE, name)
		doc.docstatus = 2
		doc.save(ignore_version=False)

	def _reject_as_admin(self, name):
		frappe.set_user("Administrator")
		frappe.db.set_value(DOCTYPE, name, "hr_api_rejected", 1)

	# --- registry

	def test_registry(self):
		self.assertEqual(
			list(KINDS),
			["leave", "attendance", "compoff", "shift", "expense", "advance", "resignation"],
		)
		kind = get_kind("attendance")
		self.assertEqual((kind.key, kind.doctype), ("attendance", DOCTYPE))
		self.assertIs(kind.withdraw_removes, True)
		allowed = frappe.allowed_http_methods_for_whitelisted_func
		self.assertEqual(allowed[attendance.request_create], ["POST"])

	# --- create

	def test_create_open_request_for_session_employee(self):
		result = attendance.request_create(self._day(0), self._day(1), MEETING, explanation="  Client visit  ")
		self.assertEqual(result["status"], "Open")
		self.assertEqual(frappe.db.get_value(DOCTYPE, result["name"], "employee"), self.seed["employee"])
		detail = requests.get("attendance", result["name"])
		self.assertEqual(set(detail), DETAIL_KEYS)
		self.assertEqual(detail["status"], "Open")
		self.assertEqual((detail["kind"], detail["title"]), ("attendance", MEETING))
		self.assertEqual(detail["attendance_reason"], ON_DUTY)
		self.assertEqual((detail["regularisation_reason"], detail["missed_punch"]), (MEETING, ""))
		self.assertEqual(detail["reason"], "Client visit")
		self.assertIsNone(detail["approver"])
		self.assertIsNone(detail["days"])
		self.assertIs(detail["can_withdraw"], True)
		self.assertIs(detail["withdraw_removes"], True)
		self.assertEqual((detail["from_date"], detail["to_date"]), (self._day(0), self._day(1)))
		self.assertEqual(detail["posting_date"], _created_on(result["name"]))
		self.assertEqual([e["action"] for e in detail["timeline"]], ["Request created"])

	def test_create_rejects_unknown_reason(self):
		for reason in ("Sick", "", "Work From Home"):
			with self.assertRaisesRegex(frappe.ValidationError, "Choose a reason for the regularisation."):
				attendance.request_create(self._day(0), self._day(0), reason)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))

	def test_create_input_checks(self):
		with self.assertRaisesRegex(frappe.ValidationError, "From date and to date are required."):
			attendance.request_create("", self._day(0), MEETING)
		for bad in ("0000-00-00", "0001-01-01", "bad"):
			with self.assertRaisesRegex(frappe.ValidationError, "^Invalid date.$"):
				attendance.request_create(bad, self._day(0), MEETING)
		with self.assertRaisesRegex(frappe.ValidationError, "Explanation is too long."):
			attendance.request_create(self._day(0), self._day(0), MEETING, explanation="x" * 1001)
		# Any other type (a JSON body can carry one) is refused by frappe's own argument type check
		# on whitelisted methods, a 417 like a ValidationError, before this code runs.
		for bad in (5, ["note"], {"text": "note"}):
			with self.assertRaises(frappe.FrappeTypeError):
				attendance.request_create(self._day(0), self._day(0), MEETING, explanation=bad)
		with self.assertRaises(frappe.FrappeTypeError):
			attendance.request_create(self._day(0), self._day(0), 5)
		joining = frappe.db.get_value("Employee", self.seed["employee"], "date_of_joining")
		before_joining = str(add_days(joining, -1))
		with self.assertRaisesRegex(
			frappe.ValidationError, "From date can not be less than employee's joining date"
		):
			attendance.request_create(before_joining, before_joining, MEETING)
		with self.assertRaisesRegex(frappe.ValidationError, "To date can not be less than from date"):
			attendance.request_create(self._day(1), self._day(0), MEETING)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "تاريخ النهاية لا يمكن أن يسبق تاريخ البداية"):
			attendance.request_create(self._day(1), self._day(0), MEETING)
		with self.assertRaisesRegex(
			frappe.ValidationError, "لا يمكن أن يسبق تاريخ البداية تاريخ انضمام الموظف"
		):
			attendance.request_create(before_joining, before_joining, MEETING)
		frappe.local.lang = "en"
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))
		name = attendance.request_create(self._day(0), self._day(0), MEETING, explanation="x" * 1000)["name"]
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "reason"), ON_DUTY)

	def test_create_future_date_allowed(self):
		name = self._create(0)
		self.assertGreater(getdate(frappe.db.get_value(DOCTYPE, name, "from_date")), getdate(nowdate()))

	def test_create_half_day_single_day_defaults_date(self):
		name = self._create(0, half_day=1)
		row = frappe.db.get_value(DOCTYPE, name, ["half_day", "half_day_date"], as_dict=True)
		self.assertEqual((row.half_day, str(row.half_day_date)), (1, self._day(0)))
		with self.assertRaisesRegex(frappe.ValidationError, "Choose the half-day date."):
			self._create(1, until=2, half_day=1)
		with self.assertRaisesRegex(
			frappe.ValidationError, "Half day date should be in between from date and to date"
		):
			self._create(1, until=2, half_day=1, half_day_date=self._day(3))
		name = self._create(1, until=2, half_day=1, half_day_date=self._day(2))
		self.assertEqual(str(frappe.db.get_value(DOCTYPE, name, "half_day_date")), self._day(2))
		name = self._create(3, half_day=0, half_day_date=self._day(3))
		self.assertIsNone(frappe.db.get_value(DOCTYPE, name, "half_day_date"))
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "اختر تاريخ نصف اليوم."):
			self._create(5, until=6, half_day=1)
		with self.assertRaisesRegex(
			frappe.ValidationError, "يجب أن يكون تاريخ نصف اليوم بين تاريخ البداية وتاريخ النهاية"
		):
			self._create(5, until=6, half_day=1, half_day_date=self._day(3))

	def test_create_overlap(self):
		self._create(0, until=1)
		with self.assertRaises(OverlappingAttendanceRequestError):
			self._create(1, until=2)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(OverlappingAttendanceRequestError, "يتداخل مع هذه الفترة"):
			self._create(1, until=2, reason=MEETING)

	def test_create_all_days_skipped(self):
		"""A lone Friday (a weekly off) marks nothing: one plain sentence, never HRMS's HTML table."""
		frappe.clear_messages()
		with self.assertRaises(frappe.ValidationError) as ctx:
			attendance.request_create(str(self.friday), str(self.friday), MEETING)
		self.assertEqual(str(ctx.exception), NOTHING)
		self.assertNotIn("<", str(frappe.local.message_log))
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "لا يوجد ما يُطلب"):
			attendance.request_create(str(self.friday), str(self.friday), MEETING)
		frappe.local.lang = "en"
		# Asking to include holidays makes the day count.
		name = attendance.request_create(str(self.friday), str(self.friday), MEETING, include_holidays=1)["name"]
		self.assertIs(requests.get("attendance", name)["include_holidays"], True)

	# --- list, status, timeline

	def test_mine_status_mapping(self):
		approved = self._create(0)
		frappe.set_user(EMPLOYEE_USER)
		rows = requests.mine(kind="attendance")
		self.assertEqual([(r["name"], r["status"]) for r in rows], [(approved, "Open")])
		self.assertEqual(set(rows[0]), SUMMARY_KEYS)
		self.assertEqual(
			(rows[0]["kind"], rows[0]["title"], rows[0]["days"], rows[0]["posting_date"]),
			("attendance", MEETING, None, _created_on(approved)),
		)

		self._submit(approved)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(requests.mine(kind="attendance")[0]["status"], "Approved")
		self.assertIs(requests.get("attendance", approved)["can_withdraw"], False)
		self._cancel(approved)
		rejected = self._create(1)
		self._reject_as_admin(rejected)
		still_open = self._create(2, reason=MEETING)

		frappe.set_user(EMPLOYEE_USER)
		statuses = {r["name"]: r["status"] for r in requests.mine(kind="attendance")}
		self.assertEqual(statuses, {approved: "Cancelled", rejected: "Rejected", still_open: "Open"})
		for status, expected in (
			("Open", [still_open]),
			("Rejected", [rejected]),
			("Cancelled", [approved]),
			("Approved", []),
		):
			self.assertEqual([r["name"] for r in requests.mine(kind="attendance", status=status)], expected)
		self.assertEqual(
			[e["action"] for e in requests.get("attendance", approved)["timeline"]],
			["Request created", "Request approved", "Request cancelled"],
		)
		detail = requests.get("attendance", rejected)
		self.assertEqual((detail["status"], detail["can_withdraw"]), ("Rejected", True))
		# Leave rows are not attendance rows.
		self.assertEqual(requests.mine(kind="leave"), [])

	def test_status_follows_the_workflow_state_for_drafts(self):
		kind = get_kind("attendance")
		row = frappe._dict(docstatus=0, hr_api_rejected=0, workflow_state="Pending HR")
		with patch.object(type(kind), "workflow_state_field", return_value="workflow_state"):
			self.assertEqual(kind.status(row), "Pending HR")
			self.assertEqual(kind.status(frappe._dict(row, docstatus=1)), "Approved")
			# Rejected in the app: Rejected whatever the state, as the Rejected filter has it.
			self.assertEqual(kind.status(frappe._dict(row, hr_api_rejected=1)), "Rejected")
			self.assertEqual(
				kind.status(frappe._dict(row, hr_api_rejected=1, workflow_state=None)), "Rejected"
			)
			self.assertEqual(kind.status(frappe._dict(row, workflow_state=None)), "Open")
			self.assertEqual(kind.summary_query_fields()[-1], "workflow_state")

	def test_is_rejection_reads_the_next_state(self):
		"""No status field: a transition rejects when it leaves the request a draft and its state is
		named Rejected or sets hr_api_rejected; submitting is approving."""
		states = [
			frappe._dict(state="Approved", doc_status="1"),
			frappe._dict(state="Rejected", doc_status="0"),
			frappe._dict(state="Declined", doc_status="0", update_field="hr_api_rejected", update_value="1"),
			frappe._dict(
				state="Rejected Final", doc_status="1", update_field="hr_api_rejected", update_value="1"
			),
			frappe._dict(state="Pending", doc_status="0"),
		]
		workflow = frappe._dict(workflow_state_field="workflow_state", states=states)
		kind = get_kind("attendance")
		with patch.object(frappe, "get_cached_doc", return_value=workflow):
			verdicts = {s.state: kind.is_rejection("wf", frappe._dict(next_state=s.state)) for s in states}
			self.assertFalse(kind.is_rejection("wf", frappe._dict(next_state="Missing")))
		self.assertEqual(
			verdicts,
			{
				"Approved": False,
				"Rejected": True,
				"Declined": True,
				"Rejected Final": False,
				"Pending": False,
			},
		)

	# --- access

	def test_get_access(self):
		name = self._create(0)
		frappe.set_user(HR_USER)  # D1: HR may open any attendance request
		self.assertIs(requests.get("attendance", name)["can_withdraw"], False)
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.PermissionError):
			requests.get("attendance", name)
		with self.assertRaises(frappe.PermissionError):
			approvals.get("attendance", name)

	# --- withdraw

	def test_withdraw_deletes_own_open(self):
		name = self._create(0, until=1)
		frappe.set_user("Administrator")
		frappe.get_doc(DOCTYPE, name).add_comment("Comment", "A note")
		frappe.get_doc(
			{
				"doctype": "PWA Notification",
				"to_user": EMPLOYEE_USER,
				"from_user": HR_USER,
				"message": "About your request",
				"reference_document_type": DOCTYPE,
				"reference_document_name": name,
			}
		).insert(ignore_permissions=True)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(
			requests.withdraw("attendance", name), {"name": name, "status": "Cancelled", "removed": True}
		)
		self.assertFalse(frappe.db.exists(DOCTYPE, name))
		self.assertFalse(frappe.db.exists("Comment", {"reference_doctype": DOCTYPE, "reference_name": name}))
		self.assertFalse(frappe.db.exists("PWA Notification", {"reference_document_name": name}))
		self.assertEqual(requests.mine(kind="attendance"), [])
		with self.assertRaises(frappe.PermissionError):
			requests.get("attendance", name)
		# The dates are free again for a corrected request.
		self.assertTrue(self._create(0, until=1))

	def test_withdraw_does_not_give_the_name_out_again(self):
		"""frappe.delete_doc rolls the series back when the deleted request was the last one; the
		next request must still get a new name, so the deleted one's delete_dynamic_links (queued
		by frappe, possibly running late) can never reach it."""
		old = self._create(0)
		frappe.set_user(EMPLOYEE_USER)
		requests.withdraw("attendance", old)
		new = self._create(0)
		self.assertNotEqual(new, old)
		self.assertGreater(int(new.rsplit("-", 1)[1]), int(old.rsplit("-", 1)[1]))
		frappe.set_user("Administrator")
		frappe.get_doc(DOCTYPE, new).add_comment("Comment", "On the new request")
		delete_dynamic_links(DOCTYPE, old)  # what frappe's queued job for the old name does
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": DOCTYPE, "reference_name": new}))

	def test_delete_guard(self):
		"""HRMS gives the Employee role delete with no if_owner: outside HR, a delete is a withdrawal
		of one's own draft, on every path (REST DELETE runs frappe.delete_doc like this)."""
		frappe.set_user(MANAGER_USER)
		salims = attendance.request_create(self._day(0), self._day(0), MEETING)["name"]
		frappe.set_user(EMPLOYEE_USER)
		# ignore_permissions: as on a site without Employee User Permissions, where frappe's own
		# check lets any employee delete any draft; the guard still refuses.
		with self.assertRaisesRegex(frappe.PermissionError, "You can only withdraw your own requests."):
			frappe.delete_doc(DOCTYPE, salims, ignore_permissions=True)
		self.assertTrue(frappe.db.exists(DOCTYPE, salims))
		own = self._create(1)
		self._submit(own)
		self._cancel(own)
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "Only open requests can be withdrawn."):
			frappe.delete_doc(DOCTYPE, own)
		self.assertTrue(frappe.db.exists(DOCTYPE, own))
		frappe.set_user(HR_USER)  # HR may delete
		frappe.delete_doc(DOCTYPE, salims)
		self.assertFalse(frappe.db.exists(DOCTYPE, salims))

	def test_system_manager_may_delete_in_desk(self):
		"""M3: deleting is desk administration (_is_privileged, as the routing guards); deciding
		stays with the HR roles (test_only_hr_roles_may_change_rejected_flag)."""
		name = self._create(0)
		frappe.set_user("Administrator")
		_ensure_user(SYSTEM_MANAGER, "Sami", ["System Manager"])
		try:
			frappe.set_user(SYSTEM_MANAGER)
			frappe.delete_doc(DOCTYPE, name)
			self.assertFalse(frappe.db.exists(DOCTYPE, name))
		finally:
			frappe.set_user("Administrator")
			frappe.delete_doc("User", SYSTEM_MANAGER, force=1, ignore_permissions=True)

	def test_withdraw_rejected(self):
		name = self._create(0)
		self._reject_as_admin(name)
		frappe.set_user(EMPLOYEE_USER)
		self.assertTrue(requests.withdraw("attendance", name)["removed"])
		self.assertFalse(frappe.db.exists(DOCTYPE, name))

	def test_withdraw_others(self):
		name = self._create(0)
		for user in (MANAGER_USER, HR_USER):
			frappe.set_user(user)
			with self.assertRaisesRegex(frappe.PermissionError, "You can only withdraw your own requests."):
				requests.withdraw("attendance", name)
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaises(frappe.PermissionError):
			requests.withdraw("attendance", "HR-ARQ-NOPE")
		self.assertTrue(frappe.db.exists(DOCTYPE, name))

	def test_withdraw_submitted(self):
		name = self._create(0)
		self._submit(name)
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "Only open requests can be withdrawn."):
			requests.withdraw("attendance", name)
		self.assertTrue(frappe.db.exists(DOCTYPE, name))

	def test_withdraw_needs_frappe_delete_permission(self):
		"""Normal permissions: a site that took delete away from the Employee role refuses it."""
		name = self._create(0)

		def no_delete(self, permtype="read", *args, **kwargs):
			return permtype != "delete"

		with patch.object(Document, "has_permission", no_delete):
			with self.assertRaises(frappe.PermissionError):
				requests.withdraw("attendance", name)
		self.assertTrue(frappe.db.exists(DOCTYPE, name))

	# --- the rejection flag guard

	def test_employee_cannot_set_or_clear_rejected_flag(self):
		name = self._create(0)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.hr_api_rejected = 1
		with self.assertRaisesRegex(frappe.ValidationError, GUARD):
			doc.save()
		self._reject_as_admin(name)
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.hr_api_rejected = 0
		with self.assertRaisesRegex(frappe.ValidationError, GUARD):
			doc.save()
		# Other edits of a rejected request are not the guard's business.
		doc = frappe.get_doc(DOCTYPE, name)
		doc.explanation = "More detail"
		doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "hr_api_rejected"), 1)
		new = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"employee": self.seed["employee"],
				"company": self.seed["company"],
				"from_date": self._day(2),
				"to_date": self._day(2),
				"reason": ON_DUTY,
				"custom_regularisation_reason": MEETING,
				"hr_api_rejected": 1,
			}
		)
		with self.assertRaisesRegex(frappe.ValidationError, GUARD):
			new.insert()
		frappe.local.lang = "ar"
		doc = frappe.get_doc(DOCTYPE, name)
		doc.hr_api_rejected = 0
		with self.assertRaisesRegex(frappe.ValidationError, "يمكن للموارد البشرية فقط رفض طلبات الحضور."):
			doc.save()

	def test_hr_may_change_rejected_flag(self):
		name = self._create(0)
		frappe.set_user(HR_USER)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.hr_api_rejected = 1
		doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "hr_api_rejected"), 1)

	def test_only_hr_roles_may_change_rejected_flag(self):
		"""D2 "Only HR": System Manager (a routing admin role) is not enough."""
		name = self._create(0)
		frappe.set_user("Administrator")
		_ensure_user(SYSTEM_MANAGER, "Sami", ["System Manager"])
		try:
			frappe.set_user(SYSTEM_MANAGER)
			doc = frappe.get_doc(DOCTYPE, name)
			doc.hr_api_rejected = 1
			with self.assertRaisesRegex(frappe.ValidationError, GUARD):
				doc.save()
		finally:
			frappe.set_user("Administrator")
			frappe.delete_doc("User", SYSTEM_MANAGER, force=1, ignore_permissions=True)

	def test_custom_field_idempotent(self):
		frappe.set_user("Administrator")
		custom_fields.ensure_custom_fields()
		custom_fields.ensure_custom_fields()
		rows = frappe.get_all(
			"Custom Field",
			{"dt": DOCTYPE, "fieldname": "hr_api_rejected"},
			["fieldtype", "read_only", "no_copy", "label", "insert_after"],
		)
		self.assertEqual(len(rows), 1)
		self.assertEqual(
			(rows[0].fieldtype, rows[0].read_only, rows[0].no_copy, rows[0].label, rows[0].insert_after),
			("Check", 1, 1, "Rejected (HR app)", "explanation"),
		)
		self.assertEqual(frappe.get_meta(DOCTYPE).track_changes, 1)

	def test_hooks_registered(self):
		events = frappe.get_hooks("doc_events")[DOCTYPE]
		self.assertIn("future.mobile.utils.approvers.guard_attendance_rejection", events["validate"])
		self.assertIn("future.mobile.kinds.base.remove_request_references", events["after_delete"])
		self.assertIn("future.mobile.utils.approvers.guard_attendance_request_delete", events["on_trash"])


class TestActiveShifts(IntegrationTestCase):
	"""attendance.active_shifts asks HRMS the way its installed version expects."""

	def test_hrms_16_passes_the_shifts_by_date(self):
		class Hrms16Request:
			def get_shifts_by_date(self):
				return {"2026-12-01": {"Day"}}, {"Day", "Night"}

			def get_active_shifts(self, shifts_by_date):
				return sorted(set.intersection(*shifts_by_date.values()))

		self.assertEqual(attendance.active_shifts(Hrms16Request()), ["Day"])

	def test_hrms_15_takes_no_argument(self):
		class Hrms15Request:
			def get_active_shifts(self):
				return ["Day", "Night"]

		self.assertEqual(attendance.active_shifts(Hrms15Request()), ["Day", "Night"])
