"""Approvals for Attendance Requests (HR decides: D1, D2, D13) and Shift Requests (the legitimate
shift approvers or HR decide: D4; atomic decision: D14), with and without a Workflow.

fatma applies; salim (her shift approver) or huda (HR User) act."""

from unittest.mock import patch

import frappe
from erpnext.setup.doctype.employee.employee import is_holiday
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days
from hrms.hr.doctype.pwa_notification.pwa_notification import PWANotification
from hrms.hr.doctype.shift_assignment.shift_assignment import MultipleShiftError

from future.mobile.api.v1 import approvals, attendance, bootstrap, leave, requests, shift
from future.mobile.tests.seed import EMPLOYEE_USER, EVENING_SHIFT, HR_USER, MANAGER_USER, SHIFT_TYPE, run
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_attendance_requests import clean_requests
from future.mobile.tests.test_leave import _free_week
from future.mobile.tests.test_shift_requests import clean_shift_requests

ATTENDANCE = "Attendance Request"
SHIFT = "Shift Request"
MEETING = "Official Meeting / Client Visit"  # a Regularisation Reason (not counted toward the limit)
NON_APPROVER = "khalid.t6@alnoor.test"  # Employee + Leave Approver, nobody's shift approver
OWN = "You cannot decide your own request."
OWN_AR = "لا يمكنك البت في طلبك."
NOTHING = "Nothing to approve: every day is a holiday, on leave or already marked that way."
NOTHING_AR = "لا يوجد ما تتم الموافقة عليه: كل يوم عطلة أو إجازة أو مسجّل بالفعل بهذه الحالة."
REASON_REQUIRED = "Please give a reason for rejecting."
NOT_OPEN = "This request is no longer open."
NOT_APPROVER = "You are not the approver for this request."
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
}
EMPLOYEE_FIELDS = ("shift_request_approver", "department")


class ApprovalTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)
		_ensure_user(NON_APPROVER, "Khalid", ["Employee", "Leave Approver"])
		cls.employees = [cls.seed["employee"], cls.seed["manager"], cls.seed["hr_employee"]]
		cls.original = {
			e: frappe.db.get_value("Employee", e, EMPLOYEE_FIELDS, as_dict=True) for e in cls.employees
		}
		cls.allow_multiple = frappe.db.get_single_value("HR Settings", "allow_multiple_shift_assignments")

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.delete_doc("User", NON_APPROVER, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self.marked = []  # Attendance a test marks itself
		self._clean()
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		self._clean()
		for name in self.marked:
			if frappe.db.get_value("Attendance", name, "docstatus") == 1:
				frappe.get_doc("Attendance", name).cancel()
			frappe.db.delete("Attendance", name)
		for employee, values in self.original.items():
			frappe.db.set_value("Employee", employee, dict(values))
		frappe.db.set_single_value("HR Settings", "allow_multiple_shift_assignments", self.allow_multiple)
		frappe.db.delete("User Permission", {"user": HR_USER, "allow": "Employee"})
		frappe.clear_cache(user=HR_USER)

	def _clean(self):
		clean_requests(self.employees)
		clean_shift_requests(self.employees)
		for name in frappe.get_all("Leave Application", {"employee": ("in", self.employees)}, pluck="name"):
			for doctype, field in (
				("Comment", "reference_name"),
				("Version", "docname"),
				("DocShare", "share_name"),
				("PWA Notification", "reference_document_name"),
			):
				frappe.db.delete(doctype, {field: name})
			frappe.db.delete("Leave Application", name)

	def _day(self, offset=0) -> str:
		return str(add_days(self.monday, offset))

	def _working_offset(self, start: int) -> int:
		"""The first offset from `start` that is a working day for fatma (no holiday or weekly off);
		days past the free week may hold one."""
		offset = start
		while is_holiday(self.seed["employee"], self._day(offset), raise_exception=False):
			offset += 1
		return offset

	def _attendance_request(self, offset=0, until=None, user=EMPLOYEE_USER) -> str:
		"""An attendance request from a working day (checked: a holiday first day would make the
		request about something else)."""
		employee = frappe.db.get_value("Employee", {"user_id": user}, "name")
		self.assertFalse(is_holiday(employee, self._day(offset), raise_exception=False), self._day(offset))
		frappe.set_user(user)
		to = offset if until is None else until
		return attendance.request_create(self._day(offset), self._day(to), MEETING)["name"]

	def _restrict_hr_to_own_employee(self):
		"""ERPNext's default for an employee's user: an Employee User Permission on all doctypes."""
		frappe.set_user("Administrator")
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": HR_USER,
				"allow": "Employee",
				"for_value": self.seed["hr_employee"],
				"apply_to_all_doctypes": 1,
			}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=HR_USER)

	def _shift_request(self, offset=0, user=EMPLOYEE_USER) -> str:
		frappe.set_user(user)
		day = self._day(offset)
		return shift.request_create(EVENING_SHIFT, day, day)["name"]

	def _mark(self, offset, status):
		"""A submitted Attendance of fatma's, as HR would mark it."""
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.seed["employee"],
				"company": self.seed["company"],
				"attendance_date": self._day(offset),
				"status": status,
			}
		).insert(ignore_permissions=True)
		doc.submit()
		self.marked.append(doc.name)
		return doc.name

	def _notifications(self, doctype, name, to_user=EMPLOYEE_USER) -> list[str]:
		return frappe.get_all(
			"PWA Notification",
			{"reference_document_type": doctype, "reference_document_name": name, "to_user": to_user},
			pluck="message",
			order_by="creation asc",
		)

	def _timeline(self, kind, name, user=EMPLOYEE_USER) -> list[str]:
		frappe.set_user(user)
		return [e["action"] for e in requests.get(kind, name)["timeline"]]

	def _versions(self, doctype, name) -> int:
		return frappe.db.count("Version", {"ref_doctype": doctype, "docname": name})


class TestAttendanceApprovals(ApprovalTestCase):
	def test_hr_queue_and_counts(self):
		name = self._attendance_request(0)
		frappe.set_user(HR_USER)
		rows = approvals.list(kind="attendance")
		self.assertEqual([r["name"] for r in rows], [name])
		self.assertEqual(
			set(rows[0]), QUEUE_KEYS | {"attendance_reason", "regularisation_reason", "missed_punch"}
		)
		self.assertEqual(
			{k: rows[0][k] for k in ("kind", "title", "attendance_reason", "employee_name", "days")},
			{
				"kind": "attendance",
				"title": MEETING,
				"attendance_reason": "On Duty",
				"employee_name": "Fatma Al-Balushi",
				"days": None,
			},
		)
		self.assertEqual(approvals.counts(), {"attendance": 1, "compoff": 0})
		frappe.set_user(MANAGER_USER)  # a leave, shift and expense approver, not HR
		self.assertEqual(approvals.counts(), {"leave": 0, "shift": 0, "expense": 0})
		with self.assertRaises(frappe.PermissionError):
			approvals.get("attendance", name)
		with self.assertRaises(frappe.PermissionError):
			approvals.act("attendance", name, "approve")
		self.assertEqual(frappe.db.get_value(ATTENDANCE, name, "docstatus"), 0)

	def test_bootstrap_for_hr_keeps_plan_2_fields(self):
		self._attendance_request(0)
		frappe.set_user(HR_USER)
		data = bootstrap.get()
		# Plan 2's rule for released builds: huda is nobody's named approver. Newer builds show the
		# attendance segment from approvals_counts.
		self.assertIs(data["is_approver"], False)
		self.assertEqual(data["approvals_count"], 0)  # Plan 2: the leave queue only
		self.assertEqual(data["approvals_counts"], {"attendance": 1, "compoff": 0})
		self.assertEqual(data["approvals_total"], 1)

	def test_get_offers_decisions_and_day_notes(self):
		"""day_notes say what approving does on the days it would not simply mark."""
		name = self._attendance_request(0, until=4)  # Monday to Friday
		self._mark(1, "Absent")  # Tuesday: overwritten as Present
		self._mark(2, "Present")  # Wednesday: already that status
		frappe.set_user(HR_USER)
		detail = approvals.get("attendance", name)
		self.assertEqual(detail["actions"], ["approve", "reject"])
		self.assertEqual(
			detail["day_notes"],
			[
				{"date": self._day(1), "note": "overwrite"},
				{"date": self._day(2), "note": "unchanged"},
				{"date": self._day(4), "note": "holiday"},  # Friday: the seeded weekly off
			],
		)
		plain = self._attendance_request(self._working_offset(7))  # a plain working day
		frappe.set_user(HR_USER)
		self.assertEqual(approvals.get("attendance", plain)["day_notes"], [])

	def test_hr_approve_creates_attendance(self):
		name = self._attendance_request(0)
		frappe.set_user(HR_USER)
		self.assertEqual(
			approvals.act("attendance", name, "approve", reason="Confirmed with the client"),
			{"name": name, "status": "Approved", "docstatus": 1},
		)
		frappe.set_user("Administrator")
		rows = frappe.get_all(
			"Attendance", {"attendance_request": name}, ["status", "docstatus", "attendance_date"]
		)
		self.assertEqual(
			[(r.status, r.docstatus, str(r.attendance_date)) for r in rows], [("Present", 1, self._day(0))]
		)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(requests.get("attendance", name)["status"], "Approved")
		# One approved event: the submit's Version row (no comment of hr_api's own).
		self.assertEqual(
			self._timeline("attendance", name),
			["Request created", "Request approved", "Confirmed with the client"],
		)
		frappe.set_user("Administrator")
		self.assertEqual(
			self._notifications(ATTENDANCE, name),
			[
				f"<strong>Your</strong> <strong>Attendance Request</strong> {name} has been "
				"<strong>Approved</strong> by <strong>Huda Al-Rawahi</strong>"
			],
		)
		frappe.set_user(HR_USER)
		self.assertEqual(approvals.list(kind="attendance"), [])

	def test_hr_reject_requires_reason(self):
		name = self._attendance_request(0)
		frappe.set_user(HR_USER)
		for reason in ("", "   "):
			with self.assertRaisesRegex(frappe.ValidationError, REASON_REQUIRED):
				approvals.act("attendance", name, "reject", reason=reason)
		self.assertEqual(frappe.db.get_value(ATTENDANCE, name, ["docstatus", "hr_api_rejected"]), (0, 0))

	def test_hr_reject_marks_rejected(self):
		name = self._attendance_request(0)
		frappe.set_user(HR_USER)
		self.assertEqual(
			approvals.act("attendance", name, "reject", reason="No client visit that day"),
			{"name": name, "status": "Rejected", "docstatus": 0},
		)
		self.assertEqual(frappe.db.get_value(ATTENDANCE, name, ["docstatus", "hr_api_rejected"]), (0, 1))
		self.assertEqual(approvals.list(kind="attendance"), [])
		self.assertEqual(approvals.counts(), {"attendance": 0, "compoff": 0})
		self.assertEqual(approvals.get("attendance", name)["actions"], [])
		with self.assertRaisesRegex(frappe.ValidationError, NOT_OPEN):
			approvals.act("attendance", name, "approve")

		self.assertEqual(
			self._timeline("attendance", name),
			["Request created", "Request rejected", "No client visit that day"],
		)
		frappe.local.lang = "ar"
		self.assertEqual(self._timeline("attendance", name)[1:], ["تم رفض الطلب", "No client visit that day"])
		frappe.local.lang = "en"
		frappe.set_user("Administrator")
		self.assertEqual(
			self._notifications(ATTENDANCE, name),
			[
				f"<strong>Your</strong> <strong>Attendance Request</strong> {name} has been "
				"<strong>Rejected</strong> by <strong>Huda Al-Rawahi</strong>"
			],
		)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual([r["name"] for r in requests.mine(kind="attendance", status="Rejected")], [name])
		self.assertEqual(requests.withdraw("attendance", name)["removed"], True)

	def test_approve_when_nothing_to_create(self):
		name = self._attendance_request(0)
		self._mark(0, "Present")  # marked after the request was made
		frappe.set_user(HR_USER)
		with self.assertRaises(frappe.ValidationError) as ctx:
			approvals.act("attendance", name, "approve")
		self.assertEqual(str(ctx.exception), NOTHING)
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.ValidationError) as ctx:
			approvals.act("attendance", name, "approve")
		self.assertEqual(str(ctx.exception), NOTHING_AR)
		self.assertEqual(frappe.db.get_value(ATTENDANCE, name, "docstatus"), 0)
		self.assertEqual(self._notifications(ATTENDANCE, name), [])

	def test_self_decision_blocked(self):
		own = self._attendance_request(0, user=HR_USER)
		frappe.set_user(HR_USER)
		self.assertEqual(approvals.list(kind="attendance"), [])
		self.assertEqual(approvals.get("attendance", own)["actions"], [])
		for decision, reason in (("approve", ""), ("reject", "Changed my mind")):
			with self.assertRaisesRegex(frappe.PermissionError, f"^{OWN}$"):
				approvals.act("attendance", own, decision, reason=reason)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.PermissionError, f"^{OWN_AR}$"):
			approvals.act("attendance", own, "approve")
		self.assertEqual(frappe.db.get_value(ATTENDANCE, own, ["docstatus", "hr_api_rejected"]), (0, 0))

	def test_desk_submit_after_rejection_is_approved(self):
		name = self._attendance_request(0)
		frappe.set_user(HR_USER)
		approvals.act("attendance", name, "reject", reason="Not agreed")
		frappe.set_user("Administrator")  # HR changes their mind in desk
		doc = frappe.get_doc(ATTENDANCE, name)
		doc.docstatus = 1
		doc.save(ignore_version=False)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(requests.get("attendance", name)["status"], "Approved")
		self.assertEqual(
			self._timeline("attendance", name),
			["Request created", "Request rejected", "Not agreed", "Request approved"],
		)
		self.assertTrue(frappe.db.exists("Attendance", {"attendance_request": name, "docstatus": 1}))

	def test_hr_restricted_by_user_permissions_cannot_open(self):
		"""D13: HR's own User Permissions apply. An HR user restricted to their own Employee (ERPNext's
		default for an employee's user) neither sees, opens nor decides a colleague's request, and
		gets the same answer as for a name that does not exist."""
		name = self._attendance_request(0)
		self._restrict_hr_to_own_employee()
		frappe.set_user(HR_USER)
		self.assertEqual(approvals.list(kind="attendance"), [])
		self.assertEqual(approvals.counts(), {"attendance": 0, "compoff": 0})
		for call in (
			lambda: approvals.get("attendance", name),
			lambda: approvals.act("attendance", name, "approve"),
			lambda: approvals.get("attendance", "HR-ARQ-00-00-99999"),
		):
			with self.assertRaisesRegex(frappe.PermissionError, f"^{NOT_APPROVER}$"):
				call()
		with self.assertRaises(frappe.PermissionError):
			requests.get("attendance", name)
		self.assertEqual(frappe.db.get_value(ATTENDANCE, name, "docstatus"), 0)


class TestLeaveHRAccess(ApprovalTestCase):
	def test_hr_restricted_by_user_permissions_cannot_open_leave(self):
		"""Plan 2's HR path to leave honours HR's User Permissions too."""
		frappe.set_user(EMPLOYEE_USER)
		name = leave.apply("Annual Leave", self._day(0), self._day(1))["name"]
		frappe.set_user(HR_USER)
		self.assertEqual(approvals.get("leave", name)["name"], name)  # unrestricted HR opens it
		self._restrict_hr_to_own_employee()
		frappe.set_user(HR_USER)
		for call in (lambda: approvals.get("leave", name), lambda: approvals.act("leave", name, "approve")):
			with self.assertRaisesRegex(frappe.PermissionError, f"^{NOT_APPROVER}$"):
				call()
		with self.assertRaises(frappe.PermissionError):
			requests.get("leave", name)
		self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Open")


class TestShiftApprovals(ApprovalTestCase):
	def test_salim_queue_and_counts(self):
		name = self._shift_request(0)
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.counts(), {"leave": 0, "shift": 1, "expense": 0})
		rows = approvals.list(kind="shift")
		self.assertEqual([r["name"] for r in rows], [name])
		self.assertEqual(set(rows[0]), QUEUE_KEYS | {"shift_type"})
		self.assertEqual(
			{k: rows[0][k] for k in ("kind", "title", "shift_type", "employee_name", "days", "reason")},
			{
				"kind": "shift",
				"title": EVENING_SHIFT,
				"shift_type": EVENING_SHIFT,
				"employee_name": "Fatma Al-Balushi",
				"days": None,
				"reason": "",
			},
		)
		detail = approvals.get("shift", name)
		self.assertEqual(detail["actions"], ["approve", "reject"])
		# fatma's open-ended General assignment covers today.
		self.assertEqual(detail["current_shift"], {"name": SHIFT_TYPE, "start": "08:00", "end": "17:00"})
		data = bootstrap.get()
		self.assertEqual(
			(data["approvals_counts"], data["approvals_count"], data["approvals_total"]),
			({"leave": 0, "shift": 1, "expense": 0}, 0, 1),
		)

	def test_approve_creates_assignment(self):
		name = self._shift_request(0)
		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			approvals.act("shift", name, "approve"), {"name": name, "status": "Approved", "docstatus": 1}
		)
		frappe.set_user("Administrator")
		assignments = frappe.get_all(
			"Shift Assignment", {"shift_request": name}, ["docstatus", "shift_type", "start_date", "end_date"]
		)
		self.assertEqual(
			[(a.docstatus, a.shift_type, str(a.start_date), str(a.end_date)) for a in assignments],
			[(1, EVENING_SHIFT, self._day(0), self._day(0))],
		)
		self.assertEqual(frappe.db.get_value(SHIFT, name, "status"), "Approved")
		self.assertEqual(
			self._notifications(SHIFT, name),
			[
				f"<strong>Your</strong> <strong>Shift Request</strong> {name} has been "
				"<strong>Approved</strong> by <strong>Salim Al-Harthy</strong>"
			],
		)
		self.assertEqual(self._timeline("shift", name), ["Request created", "Request approved"])
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.counts()["shift"], 0)

	def test_reject_requires_reason(self):
		name = self._shift_request(0)
		frappe.set_user(MANAGER_USER)
		with self.assertRaisesRegex(frappe.ValidationError, REASON_REQUIRED):
			approvals.act("shift", name, "reject")
		self.assertEqual(frappe.db.get_value(SHIFT, name, ["docstatus", "status"]), (0, "Draft"))

	def test_reject(self):
		name = self._shift_request(0)
		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			approvals.act("shift", name, "reject", reason="We are short on the day shift"),
			{"name": name, "status": "Rejected", "docstatus": 1},
		)
		self.assertFalse(frappe.db.exists("Shift Assignment", {"shift_request": name}))
		self.assertEqual(
			self._timeline("shift", name),
			["Request created", "Request rejected", "We are short on the day shift"],
		)
		frappe.set_user("Administrator")
		self.assertEqual(
			self._notifications(SHIFT, name),
			[
				f"<strong>Your</strong> <strong>Shift Request</strong> {name} has been "
				"<strong>Rejected</strong> by <strong>Salim Al-Harthy</strong>"
			],
		)

	def test_hrms_refusal_leaves_draft(self):
		"""D14: HRMS refuses the assignment; nothing of the decision remains, and the draft can still
		be decided once the cause is fixed."""
		frappe.set_user("Administrator")
		frappe.db.set_single_value("HR Settings", "allow_multiple_shift_assignments", 0)
		name = self._shift_request(0)  # fatma's open-ended General assignment covers the day
		frappe.set_user("Administrator")
		versions, comments = self._versions(SHIFT, name), frappe.db.count("Comment", {"reference_name": name})
		realtime = len(getattr(frappe.local, "_realtime_log", ()))
		frappe.set_user(MANAGER_USER)
		# A PWA Notification pushes as it is inserted (after_insert), which no rollback undoes.
		with patch.object(PWANotification, "send_push_notification") as push:
			with self.assertRaises(MultipleShiftError) as ctx:
				approvals.act("shift", name, "approve", reason="Fine by me")
		self.assertIn("already has an active Shift Assignment", str(ctx.exception))
		push.assert_not_called()

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(SHIFT, name, ["docstatus", "status"]), (0, "Draft"))
		self.assertFalse(frappe.db.exists("Shift Assignment", {"shift_request": name}))
		self.assertEqual(self._versions(SHIFT, name), versions)
		self.assertEqual(frappe.db.count("Comment", {"reference_name": name}), comments)
		self.assertEqual(self._notifications(SHIFT, name), [])  # HRMS's was held back, never sent
		self.assertEqual(len(getattr(frappe.local, "_realtime_log", ())), realtime)
		self.assertEqual(self._timeline("shift", name), ["Request created"])

		frappe.local.lang = "ar"
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(MultipleShiftError) as ctx:
			approvals.act("shift", name, "approve")
		self.assertIn("تعيين وردية نشط", str(ctx.exception))
		self.assertIn("السماح بتعيينات ورديات متعددة في التاريخ نفسه", str(ctx.exception))
		frappe.local.lang = "en"

		frappe.set_user("Administrator")
		frappe.db.set_single_value("HR Settings", "allow_multiple_shift_assignments", 1)
		frappe.set_user(MANAGER_USER)
		with patch.object(PWANotification, "send_push_notification") as push:
			self.assertEqual(approvals.act("shift", name, "approve")["status"], "Approved")
		push.assert_called_once()  # sent once the decision has held
		frappe.set_user("Administrator")
		self.assertEqual(len(self._notifications(SHIFT, name)), 1)
		self.assertTrue(frappe.db.exists("Shift Assignment", {"shift_request": name, "docstatus": 1}))

	def test_non_approver_rejected(self):
		name = self._shift_request(0)
		frappe.set_user(NON_APPROVER)  # holds Leave Approver: no bearing on shift requests
		self.assertEqual(approvals.counts(), {"leave": 0})
		with self.assertRaises(frappe.PermissionError):
			approvals.get("shift", name)
		with self.assertRaises(frappe.PermissionError):
			approvals.act("shift", name, "approve")
		self.assertEqual(frappe.db.get_value(SHIFT, name, ["docstatus", "status"]), (0, "Draft"))

	def test_hr_can_decide_any_shift(self):
		name = self._shift_request(0)
		frappe.set_user(HR_USER)
		self.assertNotIn("shift", approvals.counts())  # D9: no routed queue for HR as such
		self.assertEqual(approvals.get("shift", name)["actions"], ["approve", "reject"])
		self.assertEqual(approvals.act("shift", name, "approve")["status"], "Approved")
		frappe.set_user("Administrator")
		self.assertTrue(frappe.db.exists("Shift Assignment", {"shift_request": name, "docstatus": 1}))
		self.assertIn("by <strong>Huda Al-Rawahi</strong>", self._notifications(SHIFT, name)[0])

	def test_hr_restricted_by_user_permissions_cannot_open(self):
		name = self._shift_request(0)
		self._restrict_hr_to_own_employee()
		frappe.set_user(HR_USER)
		for call in (lambda: approvals.get("shift", name), lambda: approvals.act("shift", name, "approve")):
			with self.assertRaisesRegex(frappe.PermissionError, f"^{NOT_APPROVER}$"):
				call()
		with self.assertRaises(frappe.PermissionError):
			requests.get("shift", name)
		frappe.set_user(MANAGER_USER)  # the approver HRMS shared it with is unaffected
		self.assertEqual(approvals.get("shift", name)["actions"], ["approve", "reject"])

	def test_self_decision_blocked(self):
		frappe.set_user("Administrator")
		# Routed to salim himself, as a request filed before hr_api stopped routing requests to their
		# applicant (Plan 4 I2) or routed so in the desk by HR: filed while huda approves for him.
		frappe.db.set_value("Employee", self.seed["manager"], "shift_request_approver", HR_USER)
		own = self._shift_request(0, user=MANAGER_USER)
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["manager"], "shift_request_approver", MANAGER_USER)
		doc = frappe.get_doc(SHIFT, own)
		doc.approver = MANAGER_USER  # HR's save: HRMS shares it with him as with any approver
		doc.save()
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.list(kind="shift"), [])
		self.assertEqual(approvals.counts(), {"leave": 0, "shift": 0, "expense": 0})
		self.assertEqual(approvals.get("shift", own)["actions"], [])
		for decision, reason in (("approve", ""), ("reject", "Not needed")):
			with self.assertRaisesRegex(frappe.PermissionError, f"^{OWN}$"):
				approvals.act("shift", own, decision, reason=reason)
		self.assertEqual(frappe.db.get_value(SHIFT, own, ["docstatus", "status"]), (0, "Draft"))

	def test_stale_view_refused(self):
		"""approvals.act's expected_modified, generic for every kind."""
		name = self._shift_request(0)
		frappe.set_user(MANAGER_USER)
		seen = approvals.get("shift", name)["modified"]
		frappe.set_user("Administrator")
		frappe.get_doc(SHIFT, name).save()  # changed after salim looked
		frappe.set_user(MANAGER_USER)
		with self.assertRaisesRegex(
			frappe.ValidationError, "This request has changed. Please review it again."
		):
			approvals.act("shift", name, "approve", expected_modified=seen)
		self.assertEqual(frappe.db.get_value(SHIFT, name, ["docstatus", "status"]), (0, "Draft"))
		fresh = approvals.get("shift", name)["modified"]
		self.assertEqual(
			approvals.act("shift", name, "approve", expected_modified=fresh)["status"], "Approved"
		)

	def test_desk_decided_draft_is_not_open(self):
		"""One rule for open: a draft whose status was set in desk but never submitted is neither
		queued, counted, decidable nor "Open"; it shows the status it holds."""
		name = self._shift_request(0)
		frappe.set_user("Administrator")
		frappe.db.set_value(SHIFT, name, "status", "Approved")
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.list(kind="shift"), [])
		self.assertEqual(approvals.counts()["shift"], 0)
		self.assertEqual(approvals.get("shift", name)["actions"], [])
		with self.assertRaisesRegex(frappe.ValidationError, NOT_OPEN):
			approvals.act("shift", name, "reject", reason="Too late")
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(requests.get("shift", name)["status"], "Approved")
		self.assertEqual(requests.mine(kind="shift", status="Open"), [])
		self.assertEqual([r["name"] for r in requests.mine(kind="shift", status="Approved")], [name])

	def test_bootstrap_asks_each_approver_lookup_once(self):
		"""The shift segment and is_approver share their lookups (one query on Department Approver,
		one per Employee approver field)."""
		frappe.set_user(EMPLOYEE_USER)
		bootstrap.get()
		queries = []
		real_sql = frappe.db.sql

		def spy(query, *args, **kwargs):
			queries.append(str(query))
			return real_sql(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", spy):
			bootstrap.get()
		self.assertEqual(len([q for q in queries if "tabDepartment Approver" in q]), 1)
		self.assertEqual(len([q for q in queries if "`shift_request_approver`" in q]), 1)


WORKFLOWS = {ATTENDANCE: "hr_api Test Attendance Workflow", SHIFT: "hr_api Test Shift Workflow"}


class TestApprovalWorkflows(ApprovalTestCase):
	"""With an active Workflow, decisions are its actions (a separate `workflow_state` field)."""

	@classmethod
	def setUpClass(cls):
		# The columns are DDL (an implicit commit): add them before any test data exists, and drop
		# them again only after rolling the test data back.
		cls.added_fields = []
		for doctype in WORKFLOWS:
			if not frappe.db.exists("Custom Field", {"dt": doctype, "fieldname": "workflow_state"}):
				frappe.get_doc(
					{
						"doctype": "Custom Field",
						"dt": doctype,
						"fieldname": "workflow_state",
						"label": "Workflow State",
						"fieldtype": "Link",
						"options": "Workflow State",
						"hidden": 1,
						"allow_on_submit": 1,
						"no_copy": 1,
					}
				).insert(ignore_permissions=True)
				cls.added_fields.append(doctype)
		frappe.db.commit()
		super().setUpClass()

	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		cls._drop_workflows()
		for doctype in cls.added_fields:
			frappe.delete_doc("Custom Field", f"{doctype}-workflow_state", force=1, ignore_permissions=True)
			frappe.db.sql_ddl(f"ALTER TABLE `tab{doctype}` DROP COLUMN IF EXISTS `workflow_state`")
			frappe.clear_cache(doctype=doctype)
		frappe.db.commit()
		super().tearDownClass()

	@classmethod
	def _drop_workflows(cls):
		for doctype, workflow in WORKFLOWS.items():
			if frappe.db.exists("Workflow", workflow):
				frappe.delete_doc("Workflow", workflow, force=1, ignore_permissions=True)
			frappe.cache.hdel("workflow", doctype)
			frappe.clear_cache(doctype=doctype)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._drop_workflows()
		for doctype in WORKFLOWS:
			frappe.db.delete("Workflow Action", {"reference_doctype": doctype})
		super().tearDown()

	def _workflow(self, doctype, states, transitions):
		"""states: (state, doc_status, allow_edit, update_field, update_value); transitions: (state,
		action, next_state, allowed)."""
		frappe.set_user("Administrator")
		for state, *_rest in states:
			if not frappe.db.exists("Workflow State", state):
				frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": state}).insert(
					ignore_permissions=True
				)
		for _state, action, _next, _allowed in transitions:
			if not frappe.db.exists("Workflow Action Master", action):
				frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": action}).insert(
					ignore_permissions=True
				)
		frappe.get_doc(
			{
				"doctype": "Workflow",
				"workflow_name": WORKFLOWS[doctype],
				"document_type": doctype,
				"workflow_state_field": "workflow_state",
				"is_active": 1,
				"send_email_alert": 0,
				"states": [
					{
						"state": state,
						"doc_status": doc_status,
						"allow_edit": allow_edit,
						**({"update_field": field, "update_value": value} if field else {}),
					}
					for state, doc_status, allow_edit, field, value in states
				],
				"transitions": [
					{"state": state, "action": action, "next_state": next_state, "allowed": allowed}
					for state, action, next_state, allowed in transitions
				],
			}
		).insert(ignore_permissions=True)
		frappe.cache.hdel("workflow", doctype)

	def _attendance_workflow(self):
		self._workflow(
			ATTENDANCE,
			[
				("Pending", "0", "Employee", None, None),
				("Approved", "1", "HR User", None, None),
				("Rejected", "0", "HR User", None, None),
			],
			[("Pending", "Approve", "Approved", "HR User"), ("Pending", "Reject", "Rejected", "HR User")],
		)

	def test_workflow_shift(self):
		self._workflow(
			SHIFT,
			[("Draft", "0", "Employee", None, None), ("Approved", "1", "Employee", "status", "Approved")],
			[("Draft", "Approve", "Approved", "Employee")],
		)
		name = self._shift_request(0)
		frappe.set_user(MANAGER_USER)
		self.assertEqual([r["name"] for r in approvals.list(kind="shift")], [name])
		detail = approvals.get("shift", name)
		self.assertEqual(detail["actions"], ["Approve"])
		self.assertEqual(
			detail["action_details"], [{"action": "Approve", "label": "Approve", "is_rejection": False}]
		)

		# frappe alone would let any Employee apply the transition; hr_api's identity check does not.
		frappe.set_user(NON_APPROVER)
		with self.assertRaises(frappe.PermissionError):
			approvals.get("shift", name)
		with self.assertRaises(frappe.PermissionError):
			approvals.act("shift", name, "Approve")

		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			approvals.act("shift", name, "Approve"), {"name": name, "status": "Approved", "docstatus": 1}
		)
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value(SHIFT, name, ["workflow_state", "status"]), ("Approved", "Approved")
		)
		self.assertTrue(frappe.db.exists("Shift Assignment", {"shift_request": name, "docstatus": 1}))
		self.assertEqual(len(self._notifications(SHIFT, name)), 1)

	def test_workflow_shift_refusal_leaves_draft(self):
		"""D14 on the workflow path: the transition submits, HRMS refuses the assignment, and nothing
		of the decision remains, the workflow state and HRMS's notification included."""
		self._workflow(
			SHIFT,
			[("Draft", "0", "Employee", None, None), ("Approved", "1", "Employee", "status", "Approved")],
			[("Draft", "Approve", "Approved", "Employee")],
		)
		frappe.db.set_single_value("HR Settings", "allow_multiple_shift_assignments", 0)
		name = self._shift_request(0)  # fatma's open-ended General assignment covers the day
		frappe.set_user("Administrator")
		versions = self._versions(SHIFT, name)
		realtime = len(getattr(frappe.local, "_realtime_log", ()))
		frappe.set_user(MANAGER_USER)
		with patch.object(PWANotification, "send_push_notification") as push:
			with self.assertRaises(MultipleShiftError):
				approvals.act("shift", name, "Approve")
		push.assert_not_called()
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value(SHIFT, name, ["docstatus", "status", "workflow_state"]), (0, "Draft", "Draft")
		)
		self.assertFalse(frappe.db.exists("Shift Assignment", {"shift_request": name}))
		self.assertEqual(self._versions(SHIFT, name), versions)
		self.assertFalse(frappe.db.exists("Comment", {"reference_name": name, "comment_type": "Workflow"}))
		self.assertEqual(self._notifications(SHIFT, name), [])
		self.assertEqual(len(getattr(frappe.local, "_realtime_log", ())), realtime)

		frappe.db.set_single_value("HR Settings", "allow_multiple_shift_assignments", 1)
		frappe.set_user(MANAGER_USER)
		with patch.object(PWANotification, "send_push_notification") as push:
			self.assertEqual(approvals.act("shift", name, "Approve")["status"], "Approved")
		push.assert_called_once()
		frappe.set_user("Administrator")
		self.assertEqual(len(self._notifications(SHIFT, name)), 1)

	def test_workflow_shift_transition_without_a_decision_notifies_nobody(self):
		"""The held-back notification goes out only when the transition changed `status` to a
		decision: a hand-over to another draft state is not one."""
		self._workflow(
			SHIFT,
			[
				("Draft", "0", "Employee", None, None),
				("Pending", "0", "Employee", None, None),
				("Approved", "1", "Employee", "status", "Approved"),
			],
			[("Draft", "Review", "Pending", "Employee"), ("Pending", "Approve", "Approved", "Employee")],
		)
		name = self._shift_request(0)
		frappe.set_user(MANAGER_USER)
		with patch.object(PWANotification, "send_push_notification") as push:
			self.assertEqual(approvals.act("shift", name, "Review")["status"], "Pending")
		push.assert_not_called()
		frappe.set_user("Administrator")
		self.assertEqual(self._notifications(SHIFT, name), [])

	def test_workflow_attendance(self):
		self._attendance_workflow()
		name = self._attendance_request(0)
		frappe.set_user(HR_USER)
		self.assertEqual([r["name"] for r in approvals.list(kind="attendance")], [name])
		self.assertEqual(
			approvals.get("attendance", name)["action_details"],
			[
				{"action": "Approve", "label": "Approve", "is_rejection": False},
				{"action": "Reject", "label": "Reject", "is_rejection": True},
			],
		)
		self.assertEqual(
			approvals.act("attendance", name, "Approve"), {"name": name, "status": "Approved", "docstatus": 1}
		)
		self.assertTrue(frappe.db.exists("Attendance", {"attendance_request": name, "docstatus": 1}))
		frappe.set_user("Administrator")
		self.assertEqual(len(self._notifications(ATTENDANCE, name)), 1)

	def test_workflow_attendance_nothing_to_approve(self):
		self._attendance_workflow()
		name = self._attendance_request(0)
		self._mark(0, "Present")
		frappe.set_user(HR_USER)
		with self.assertRaises(frappe.ValidationError) as ctx:
			approvals.act("attendance", name, "Approve")
		self.assertEqual(str(ctx.exception), NOTHING)  # our sentence, not HRMS's HTML table
		self.assertEqual(frappe.db.get_value(ATTENDANCE, name, "docstatus"), 0)

	def test_workflow_attendance_rejection_with_nothing_to_mark(self):
		"""D2: a rejection never fails on HRMS's "nothing to mark" validation (it marks nothing)."""
		self._attendance_workflow()
		name = self._attendance_request(0)
		self._mark(0, "Present")  # approving would now mark nothing
		frappe.set_user(HR_USER)
		self.assertEqual(
			approvals.act("attendance", name, "Reject", reason="Already marked"),
			{"name": name, "status": "Rejected", "docstatus": 0},
		)

	def test_workflow_self_decision_blocked(self):
		self._attendance_workflow()
		own = self._attendance_request(0, user=HR_USER)
		frappe.set_user(HR_USER)
		self.assertEqual(approvals.get("attendance", own)["actions"], [])
		for action, reason in (("Approve", ""), ("Reject", "Changed my mind")):
			with self.assertRaisesRegex(frappe.PermissionError, f"^{OWN}$"):
				approvals.act("attendance", own, action, reason=reason)
		self.assertEqual(
			frappe.db.get_value(ATTENDANCE, own, ["docstatus", "workflow_state"]), (0, "Pending")
		)

	def test_workflow_attendance_rejection_state_is_not_open(self):
		self._attendance_workflow()
		name = self._attendance_request(0)
		flagged = self._attendance_request(2)
		frappe.set_user("Administrator")
		frappe.db.set_value(ATTENDANCE, flagged, "hr_api_rejected", 1)  # rejected in the app earlier
		frappe.set_user(HR_USER)
		with self.assertRaisesRegex(frappe.ValidationError, REASON_REQUIRED):
			approvals.act("attendance", name, "Reject")
		self.assertEqual(
			approvals.act("attendance", name, "Reject", reason="Not agreed"),
			{"name": name, "status": "Rejected", "docstatus": 0},
		)
		self.assertEqual(approvals.list(kind="attendance"), [])
		self.assertEqual(approvals.counts(), {"attendance": 0, "compoff": 0})
		self.assertEqual(approvals.get("attendance", name)["actions"], [])
		with self.assertRaisesRegex(frappe.ValidationError, NOT_OPEN):
			approvals.act("attendance", name, "Approve")
		frappe.set_user("Administrator")
		self.assertIn("<strong>Rejected</strong> by", self._notifications(ATTENDANCE, name)[0])
		self.assertEqual(self._timeline("attendance", name), ["Request created", "Rejected", "Not agreed"])
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(requests.mine(kind="attendance", status="Open"), [])
		self.assertEqual(
			sorted(r["name"] for r in requests.mine(kind="attendance", status="Rejected")),
			sorted([name, flagged]),
		)

	def test_workflow_create_returns_the_workflow_state(self):
		"""M9: create answers with the status the request then shows, its workflow state here."""
		self._attendance_workflow()
		frappe.set_user(EMPLOYEE_USER)
		day = self._day(self._working_offset(0))
		result = attendance.request_create(day, day, MEETING)
		self.assertEqual(result["status"], "Pending")
		self.assertEqual(requests.get("attendance", result["name"])["status"], "Pending")

	def test_reason_stored_the_same_way_on_both_paths(self):
		"""M10: an approval's reason is Info and a rejection's a Comment, with or without a workflow."""
		direct = self._attendance_request(self._working_offset(0))
		frappe.set_user(HR_USER)
		approvals.act("attendance", direct, "approve", reason="Fine, direct")
		self._attendance_workflow()
		flowed = self._attendance_request(self._working_offset(2))
		rejected = self._attendance_request(self._working_offset(4))
		frappe.set_user(HR_USER)
		approvals.act("attendance", flowed, "Approve", reason="Fine, workflow")
		approvals.act("attendance", rejected, "Reject", reason="No, workflow")
		frappe.set_user("Administrator")
		for name, text, comment_type in (
			(direct, "Fine, direct", "Info"),
			(flowed, "Fine, workflow", "Info"),
			(rejected, "No, workflow", "Comment"),
		):
			self.assertEqual(
				frappe.get_all("Comment", {"reference_name": name, "content": text}, pluck="comment_type"),
				[comment_type],
			)
