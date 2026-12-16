"""Plan 3 final review fixes: a rejected Shift Request frees its dates (I1), the HR access audit
(I3), atomic leave decisions (M1), the attendance request's shift (M2), the attendance queue's
limit and counts (M4, M5), a workflow submit queued in the background (M7) and the create status
(M9).

fatma applies; salim (her leave and shift approver) or huda (HR User) act."""

from unittest.mock import patch

import frappe
from frappe import _
from hrms.hr.doctype.leave_application.leave_application import LeaveApplication
from hrms.hr.doctype.pwa_notification.pwa_notification import PWANotification
from hrms.hr.doctype.shift_request.shift_request import OverlappingShiftRequestError

from future.mobile.api.v1 import approvals, attendance, leave, requests, shift
from future.mobile.kinds import attendance as attendance_kind
from future.mobile.kinds import get_kind
from future.mobile.tests.seed import EMPLOYEE_USER, EVENING_SHIFT, HR_USER, MANAGER_USER
from future.mobile.tests.test_approvals_attendance_shift import ATTENDANCE, MEETING, SHIFT, ApprovalTestCase
from future.mobile.utils import approvers

LEAVE = "Leave Application"
MULTIPLE_SHIFTS = (
	"There are multiple shifts assigned to the employee for the same period. Please mention the shift"
)
EARLY_SHIFT = "HR API Early"
INACTIVE = "Transactions cannot be created for an Inactive Employee {0}."


class TestRejectedShiftRequestFreesDates(ApprovalTestCase):
	def _request(self, first, last):
		frappe.set_user(EMPLOYEE_USER)
		return shift.request_create(EVENING_SHIFT, self._day(first), self._day(last))["name"]

	def test_reject_then_request_the_same_dates_again(self):
		rejected = self._request(0, 2)
		frappe.set_user(MANAGER_USER)
		approvals.act("shift", rejected, "reject", reason="Wrong dates")
		again = self._request(0, 2)  # HRMS alone would refuse: the rejected one is not cancelled
		self.assertNotEqual(again, rejected)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(requests.get("shift", rejected)["status"], "Rejected")
		# The approver's save and submit validate again, and the rejected one does not block them.
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.act("shift", again, "approve")["status"], "Approved")
		frappe.set_user("Administrator")
		self.assertTrue(frappe.db.exists("Shift Assignment", {"shift_request": again, "docstatus": 1}))

	def test_open_ended_rejected_request_frees_every_later_date(self):
		frappe.set_user(EMPLOYEE_USER)
		rejected = shift.request_create(EVENING_SHIFT, self._day(0), None)["name"]
		frappe.set_user(MANAGER_USER)
		approvals.act("shift", rejected, "reject", reason="Not open-ended")
		self.assertTrue(self._request(30, 31))

	def test_open_and_approved_overlaps_are_still_refused(self):
		open_ = self._request(0, 2)
		with self.assertRaises(OverlappingShiftRequestError):
			self._request(1, 1)
		frappe.set_user(MANAGER_USER)
		approvals.act("shift", open_, "approve")
		with self.assertRaises(OverlappingShiftRequestError) as ctx:
			self._request(2, 3)
		self.assertIn("overlaps within this period", str(ctx.exception))
		frappe.local.lang = "ar"
		with self.assertRaises(OverlappingShiftRequestError) as ctx:
			self._request(2, 3)
		self.assertIn("يتداخل مع هذه الفترة", str(ctx.exception))

	def test_create_returns_the_kinds_status(self):
		frappe.set_user(EMPLOYEE_USER)
		result = shift.request_create(EVENING_SHIFT, self._day(0), self._day(0))
		self.assertEqual(result["status"], requests.get("shift", result["name"])["status"])
		self.assertEqual(result["status"], "Open")


class TestHRAccessAudit(ApprovalTestCase):
	def _row(self):
		frappe.set_user("Administrator")
		return next((r for r in approvers.audit_hr_access() if r["user"] == HR_USER), None)

	def test_lists_hr_restricted_to_their_own_employee(self):
		self.assertIsNone(self._row())  # the seed leaves huda unrestricted
		self._restrict_hr_to_own_employee()
		row = self._row()
		self.assertEqual(row["doctypes"], [LEAVE, ATTENDANCE, SHIFT, "Expense Claim"])
		self.assertEqual(row["allowed_employees"], [self.seed["hr_employee"]])
		self.assertGreater(row["hidden_employees"], 0)
		self.assertIn("A User Permission on Employee limits this HR user to", row["reason"])
		frappe.local.lang = "ar"
		self.assertIn("يقيّد إذن مستخدم على الموظف", self._row()["reason"])

	def test_permission_for_another_doctype_only_is_not_listed(self):
		frappe.set_user("Administrator")
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": HR_USER,
				"allow": "Employee",
				"for_value": self.seed["hr_employee"],
				"apply_to_all_doctypes": 0,
				"applicable_for": "Employee Checkin",
			}
		).insert(ignore_permissions=True)
		self.assertIsNone(self._row())

	def test_system_manager_only(self):
		self._restrict_hr_to_own_employee()
		for user in (HR_USER, MANAGER_USER, EMPLOYEE_USER):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				approvers.audit_hr_access()
		allowed = frappe.allowed_http_methods_for_whitelisted_func
		self.assertEqual(allowed[approvers.audit_hr_access], ["GET"])


class TestAtomicLeaveDecision(ApprovalTestCase):
	def test_hrms_refusal_on_submit_leaves_the_draft_and_tells_nobody(self):
		"""M1: HRMS refuses at on_submit (e.g. leave already carried forward) after the status save
		has run its on_update; nothing of the decision remains, its push included."""
		frappe.set_user(EMPLOYEE_USER)
		name = leave.apply("Annual Leave", self._day(0), self._day(1))["name"]
		frappe.set_user("Administrator")
		versions, comments = self._versions(LEAVE, name), frappe.db.count("Comment", {"reference_name": name})
		realtime = len(getattr(frappe.local, "_realtime_log", ()))

		def refuse(doc):
			frappe.throw("The leave balance has already been carry-forwarded.")

		frappe.set_user(MANAGER_USER)
		with patch.object(LeaveApplication, "on_submit", refuse):
			with patch.object(PWANotification, "send_push_notification") as push:
				with self.assertRaisesRegex(frappe.ValidationError, "carry-forwarded"):
					approvals.act("leave", name, "approve", reason="Enjoy")
		push.assert_not_called()
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(LEAVE, name, ["docstatus", "status"]), (0, "Open"))
		self.assertEqual(self._notifications(LEAVE, name), [])
		self.assertEqual(self._versions(LEAVE, name), versions)
		self.assertEqual(frappe.db.count("Comment", {"reference_name": name}), comments)
		self.assertEqual(len(getattr(frappe.local, "_realtime_log", ())), realtime)

		frappe.set_user(MANAGER_USER)
		with patch.object(PWANotification, "send_push_notification") as push:
			self.assertEqual(approvals.act("leave", name, "approve", reason="Enjoy")["status"], "Approved")
		push.assert_called_once()
		frappe.set_user("Administrator")
		self.assertEqual(len(self._notifications(LEAVE, name)), 1)
		self.assertIn("<strong>Approved</strong>", self._notifications(LEAVE, name)[0])
		self.assertEqual(
			frappe.get_all("Comment", {"reference_name": name, "content": "Enjoy"}, pluck="comment_type"),
			["Info"],
		)


class TestAttendanceRequestShift(ApprovalTestCase):
	def _assignment(self, shift_type, first, last):
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Shift Assignment",
				"employee": self.seed["employee"],
				"company": self.seed["company"],
				"shift_type": shift_type,
				"start_date": self._day(first),
				"end_date": self._day(last),
			}
		).insert(ignore_permissions=True)
		doc.submit()
		self.addCleanup(self._drop_assignment, doc.name)
		return doc.name

	def _early_shift(self):
		"""A third Shift Type whose timings overlap neither General nor Evening (fatma's open-ended
		General assignment overlaps any other General one, whatever the dates)."""
		frappe.set_user("Administrator")
		if not frappe.db.exists("Shift Type", EARLY_SHIFT):
			frappe.get_doc(
				{
					"doctype": "Shift Type",
					"name": EARLY_SHIFT,
					"start_time": "05:00:00",
					"end_time": "07:30:00",
				}
			).insert(ignore_permissions=True)
			self.addCleanup(frappe.db.delete, "Shift Type", EARLY_SHIFT)
		return EARLY_SHIFT

	def _drop_assignment(self, name):
		frappe.set_user("Administrator")
		if frappe.db.get_value("Shift Assignment", name, "docstatus") == 1:
			frappe.get_doc("Shift Assignment", name).cancel()
		frappe.db.delete("Shift Assignment", name)

	def test_multiple_assignments_take_the_shift_starting_latest(self):
		"""M2: two dated assignments cover the period; HRMS would ask for a shift the app's form does
		not have."""
		frappe.set_user("Administrator")
		frappe.db.set_single_value("HR Settings", "allow_multiple_shift_assignments", 1)
		self._assignment(self._early_shift(), -3, 5)
		self._assignment(EVENING_SHIFT, -1, 5)
		day = self._working_offset(0)
		name = self._attendance_request(day)
		self.assertEqual(frappe.db.get_value(ATTENDANCE, name, "shift"), EVENING_SHIFT)

	def test_one_assignment_is_left_to_hrms(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("HR Settings", "allow_multiple_shift_assignments", 1)
		self._assignment(self._early_shift(), -3, 5)
		name = self._attendance_request(self._working_offset(0))
		self.assertEqual(frappe.db.get_value(ATTENDANCE, name, "shift"), EARLY_SHIFT)

	def test_hrms_messages_in_arabic(self):
		frappe.local.lang = "ar"
		for message in (MULTIPLE_SHIFTS, INACTIVE):
			self.assertNotEqual(_(message), message)

	def test_create_returns_the_kinds_status(self):
		frappe.set_user(EMPLOYEE_USER)
		day = self._day(self._working_offset(0))
		result = attendance.request_create(day, day, MEETING)
		self.assertEqual(result["status"], requests.get("attendance", result["name"])["status"])
		self.assertEqual(result["status"], "Open")


class TestQueueLimitsAndCounts(ApprovalTestCase):
	def test_attendance_queue_lists_the_newest_but_counts_all(self):
		"""M4: the list is capped; the count is the database's COUNT of every open request."""
		older = self._attendance_request(self._working_offset(0))
		newer = self._attendance_request(self._working_offset(2))
		frappe.set_user(HR_USER)
		with patch.object(attendance_kind, "QUEUE_LIMIT", 1):
			self.assertEqual([r["name"] for r in approvals.list(kind="attendance")], [newer])
			self.assertEqual(approvals.counts(), {"attendance": 2, "compoff": 0})
		self.assertEqual([r["name"] for r in approvals.list(kind="attendance")], [newer, older])
		self.assertEqual(attendance_kind.QUEUE_LIMIT, 100)

	def test_hr_leave_queue_checks_read_access_in_one_query(self):
		"""M5: HR's read check on the routed rows is one permission-aware query, not one document
		load per row; HR User Permissions still apply."""
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["employee"], "leave_approver", HR_USER)
		self.addCleanup(
			frappe.db.set_value, "Employee", self.seed["employee"], "leave_approver", MANAGER_USER
		)
		frappe.set_user(EMPLOYEE_USER)
		names = {
			leave.apply("Annual Leave", self._day(0), self._day(0))["name"],
			leave.apply("Annual Leave", self._day(2), self._day(2))["name"],
		}
		frappe.set_user(HR_USER)
		real = frappe.has_permission
		per_doc = []

		def spy(*args, **kwargs):
			if kwargs.get("doc"):
				per_doc.append(kwargs["doc"])
			return real(*args, **kwargs)

		with patch.object(frappe, "has_permission", spy):
			self.assertEqual(approvals.count("leave"), 2)
			self.assertEqual({r["name"] for r in approvals.list(kind="leave")}, names)
		self.assertEqual(per_doc, [])
		self._restrict_hr_to_own_employee()
		frappe.set_user(HR_USER)
		self.assertEqual(approvals.count("leave"), 0)


class TestWorkflowSubmitQueued(ApprovalTestCase):
	"""M7: with queue_in_background, frappe's apply_workflow queues the submit and returns None."""

	def test_attendance(self):
		name = self._attendance_request(self._working_offset(0))
		frappe.set_user(HR_USER)
		doc = frappe.get_doc(ATTENDANCE, name)
		with patch("future.mobile.kinds.base.apply_workflow", return_value=None) as queued:
			get_kind("attendance").apply_workflow_action(doc, "Approve", False)
		queued.assert_called_once()
		self.assertEqual(doc.docstatus, 0)
		frappe.set_user("Administrator")
		self.assertEqual(self._notifications(ATTENDANCE, name), [])

	def test_shift(self):
		name = self._shift_request(0)
		frappe.set_user(MANAGER_USER)
		doc = frappe.get_doc(SHIFT, name)
		doc.status = "Approved"  # what a workflow state's update_field would set before queueing
		with patch("future.mobile.kinds.base.apply_workflow", return_value=None):
			get_kind("shift").apply_workflow_action(doc, "Approve", False)
		self.assertEqual((doc.docstatus, doc.status), (0, "Draft"))  # reloaded
		frappe.set_user("Administrator")
		self.assertEqual(self._notifications(SHIFT, name), [])
