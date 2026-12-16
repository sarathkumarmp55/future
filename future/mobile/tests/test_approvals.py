from unittest.mock import patch

import frappe
from frappe.model.workflow import apply_workflow
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate
from hrms.hr.doctype.leave_application.leave_application import get_leave_balance_on

from future.mobile.api.v1 import approvals, bootstrap, leave, requests
from future.mobile.custom_fields import ensure_property_setters
from future.mobile.tests.seed import run
from future.mobile.tests.test_leave import _free_week
from future.mobile.utils import approvers

EMPLOYEE_USER = "fatma@alnoor.test"
MANAGER_USER = "salim@alnoor.test"
OTHER_APPROVER = "khalid.approver@alnoor.test"
HR_MANAGER = "mariam.hrm@alnoor.test"
COLLEAGUE = "pal.colleague@alnoor.test"
LWP = "Unpaid Test Leave"
WORKFLOW = "hr_api Test Leave Workflow"
WITHDRAWN_MESSAGE = "This request was withdrawn and can no longer be changed."
NO_ACCESS_MESSAGE = "Your access does not allow you to decide this request."
DETAIL_KEYS = {
	"name",
	"kind",
	"title",
	"employee",
	"employee_name",
	"leave_type",
	"from_date",
	"to_date",
	"half_day",
	"half_day_date",
	"days",
	"status",
	"posting_date",
	"reason",
	"approver",
	"can_withdraw",
	"timeline",
	"employee_balance",
	"team_overlaps",
	"actions",
	"action_details",
	"modified",  # Task 5 fix round 1: for act's expected_modified
	"decidable_in_app",  # Plan 4 final fixes: True for leave (always decided in the app)
	"not_decidable_reason",
	"progress",  # each approval level and its result
}
APPROVE_DETAIL = {"action": "approve", "label": "Approve", "is_rejection": False}
REJECT_DETAIL = {"action": "reject", "label": "Reject", "is_rejection": True}


def _ensure_user(email, first, roles):
	if frappe.db.exists("User", email):
		return
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": first,
			"user_type": "System User",
			"send_welcome_email": 0,
		}
	)
	for role in roles:
		user.append("roles", {"role": role})
	user.insert(ignore_permissions=True)


def _make_employee(user, first, company):
	"""An Employee for `user`; ERPNext then gives the user an Employee User Permission (applied to
	all doctypes), which hides other employees' Leave Applications unless shared."""
	_drop_employee(user)
	return (
		frappe.get_doc(
			{
				"doctype": "Employee",
				"custom_payroll_group": "Staff",
				"first_name": first,
				"gender": "Male",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"company": company,
				"status": "Active",
				"user_id": user,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


def _drop_employee(user):
	for name in frappe.get_all("Employee", {"user_id": user}, pluck="name"):
		frappe.db.delete("Employee", name)
	frappe.db.delete("User Permission", {"user": user})
	frappe.clear_cache(user=user)


def _drop_workflow():
	if frappe.db.exists("Workflow", WORKFLOW):
		frappe.delete_doc("Workflow", WORKFLOW, force=1, ignore_permissions=True)
	frappe.cache.hdel("workflow", "Leave Application")
	frappe.clear_cache(doctype="Leave Application")


class TestApprovals(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		ensure_property_setters()
		cls.monday = _free_week(cls.seed)
		if not frappe.db.exists("Leave Type", LWP):
			frappe.get_doc({"doctype": "Leave Type", "leave_type_name": LWP, "is_lwp": 1}).insert(
				ignore_permissions=True
			)
		_ensure_user(OTHER_APPROVER, "Khalid", ["Employee", "Leave Approver"])
		_ensure_user(HR_MANAGER, "Mariam", ["Employee", "HR Manager"])
		_ensure_user(COLLEAGUE, "Pal", ["Employee"])
		cls._prevent_self = frappe.db.get_single_value("HR Settings", "prevent_self_leave_approval")
		cls._employees = {
			e: frappe.db.get_value("Employee", e, ["leave_approver", "department", "status"], as_dict=True)
			for e in (cls.seed["employee"], cls.seed["manager"])
		}

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		_drop_workflow()
		frappe.db.set_single_value("HR Settings", "prevent_self_leave_approval", cls._prevent_self)
		for user in (OTHER_APPROVER, HR_MANAGER, COLLEAGUE):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		_drop_workflow()
		self._clean()
		frappe.db.set_single_value("HR Settings", "prevent_self_leave_approval", 0)
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		_drop_workflow()
		self._clean()
		for employee, values in self._employees.items():
			frappe.db.set_value("Employee", employee, values)
		frappe.db.delete("Department Approver", {"approver": ("in", [OTHER_APPROVER, COLLEAGUE])})
		_drop_employee(OTHER_APPROVER)
		for name in frappe.get_all("Department", {"department_name": "HR API Team Dept"}, pluck="name"):
			frappe.db.delete("Department", name)

	def _clean(self):
		names = frappe.get_all(
			"Leave Application",
			{"employee": ("in", [self.seed["employee"], self.seed["manager"]])},
			pluck="name",
		)
		for name in names:
			for doctype, field in (
				("Comment", "reference_name"),
				("Version", "docname"),
				("Leave Ledger Entry", "transaction_name"),
				("PWA Notification", "reference_document_name"),
				("Workflow Action", "reference_name"),
				("DocShare", "share_name"),
			):
				frappe.db.delete(doctype, {field: name})
			frappe.db.delete("Leave Application", name)

	def _day(self, offset):
		return str(add_days(self.monday, offset))

	def _apply(self, start=0, end=1, leave_type="Annual Leave", reason="Family visit"):
		frappe.set_user(EMPLOYEE_USER)
		return leave.apply(leave_type, self._day(start), self._day(end), reason=reason)["name"]

	def _route_manager_to_himself(self):
		"""salim becomes his own Employee.leave_approver, so he is a legitimate approver of his own leave."""
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["manager"], "leave_approver", MANAGER_USER)

	def _forge_route(self, name, user):
		"""Re-route a draft bypassing every check (what a raw DB write could do)."""
		frappe.set_user("Administrator")
		frappe.db.set_value("Leave Application", name, "leave_approver", user)

	def _department_approver(self, user):
		"""Put fatma in a department whose leave approvers list `user`."""
		frappe.set_user("Administrator")
		department = frappe.db.get_value(
			"Department", {"department_name": "Operations", "company": self.seed["company"]}
		)
		dept = frappe.get_doc("Department", department)
		dept.append("leave_approvers", {"approver": user})
		dept.save(ignore_permissions=True)
		frappe.db.set_value("Employee", self.seed["employee"], "department", department)

	def _manager_own_application(self, leave_approver=MANAGER_USER):
		"""salim's own application, routed to himself (for the self-approval guard)."""
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.seed["manager"],
				"leave_type": LWP,
				"from_date": self._day(3),
				"to_date": self._day(3),
				"company": self.seed["company"],
				"posting_date": nowdate(),
				"leave_approver": leave_approver,
			}
		).insert(ignore_permissions=True)
		return doc.name

	def _balance(self, leave_type="Annual Leave"):
		frappe.set_user("Administrator")
		return flt(
			get_leave_balance_on(
				self.seed["employee"],
				leave_type,
				self._day(0),
				self._day(1),
				consider_all_leaves_in_the_allocation_period=True,
			)
		)

	# --- whitelisting

	def test_http_methods(self):
		allowed = frappe.allowed_http_methods_for_whitelisted_func
		self.assertEqual(allowed[approvals.list], ["GET"])
		self.assertEqual(allowed[approvals.get], ["GET"])
		self.assertEqual(allowed[approvals.act], ["POST"])

	# --- list and bootstrap count

	def test_list_shows_application_to_its_approver(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		rows = approvals.list("leave")
		self.assertEqual([r["name"] for r in rows], [name])
		row = rows[0]
		self.assertEqual(
			set(row),
			{
				"name",
				"kind",
				"title",
				"employee_name",
				"leave_type",
				"from_date",
				"to_date",
				"days",
				"posting_date",
				"reason",
			},
		)
		self.assertEqual(row["employee_name"], "Fatma Al-Balushi")
		self.assertEqual(row["leave_type"], "Annual Leave")
		self.assertEqual(row["from_date"], self._day(0))
		self.assertEqual(row["to_date"], self._day(1))
		self.assertEqual(row["days"], 2)
		self.assertEqual(
			row["posting_date"], str(frappe.db.get_value("Leave Application", row["name"], "posting_date"))
		)
		self.assertEqual(row["reason"], "Family visit")
		self.assertEqual(bootstrap.get()["approvals_count"], 1)

	def test_list_newest_first_and_only_open_drafts(self):
		first = self._apply(start=0, end=0)
		second = self._apply(start=1, end=1)
		withdrawn = self._apply(start=2, end=2)
		leave.withdraw(withdrawn)
		frappe.set_user(MANAGER_USER)
		self.assertEqual([r["name"] for r in approvals.list()], [second, first])

	def test_list_excludes_own_and_others_queues(self):
		self._apply()
		own = self._manager_own_application()
		frappe.set_user(MANAGER_USER)
		self.assertNotIn(own, [r["name"] for r in approvals.list()])
		for user in (EMPLOYEE_USER, OTHER_APPROVER, HR_MANAGER):
			frappe.set_user(user)
			self.assertEqual(approvals.list(), [], user)
			self.assertEqual(bootstrap.get()["approvals_count"], 0, user)

	def test_bootstrap_count_zero_without_requests(self):
		frappe.set_user(MANAGER_USER)
		self.assertEqual(bootstrap.get()["approvals_count"], 0)
		self.assertIsInstance(bootstrap.get()["approvals_count"], int)

	def test_unsupported_kind(self):
		frappe.set_user(MANAGER_USER)
		for call in (
			lambda: approvals.list("overtime"),
			lambda: approvals.get("overtime", "X"),
			lambda: approvals.act("overtime", "X", "approve"),
		):
			with self.assertRaises(frappe.ValidationError):
				call()

	# --- act: approve / reject

	def test_approve_submits_and_consumes_balance(self):
		name = self._apply()
		before = self._balance()
		frappe.set_user(MANAGER_USER)
		r = approvals.act("leave", name, "approve")
		self.assertEqual(r, {"name": name, "status": "Approved", "docstatus": 1})
		frappe.set_user("Administrator")
		row = frappe.db.get_value("Leave Application", name, ["status", "docstatus"], as_dict=True)
		self.assertEqual((row.status, row.docstatus), ("Approved", 1))
		ledger = frappe.get_all(
			"Leave Ledger Entry",
			{"transaction_type": "Leave Application", "transaction_name": name, "docstatus": 1},
			pluck="leaves",
		)
		self.assertEqual(ledger, [-2])
		self.assertEqual(self._balance(), before - 2)
		self.assertEqual(approvals.list(), [])

	def test_stale_view_refused(self):
		"""approvals.act's expected_modified: fatma edits her application after salim opened it."""
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		seen = approvals.get("leave", name)["modified"]
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc("Leave Application", name)
		doc.description = "Family visit, two days"
		doc.save()
		frappe.set_user(MANAGER_USER)
		with self.assertRaisesRegex(
			frappe.ValidationError, "This request has changed. Please review it again."
		):
			approvals.act("leave", name, "approve", expected_modified=seen)
		self.assertEqual(frappe.db.get_value("Leave Application", name, "docstatus"), 0)
		fresh = approvals.get("leave", name)["modified"]
		self.assertNotEqual(fresh, seen)
		self.assertEqual(
			approvals.act("leave", name, "approve", expected_modified=fresh)["status"], "Approved"
		)

	def test_approve_with_reason_adds_info_comment(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		approvals.act("leave", name, "approve", reason="Enjoy")
		comments = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Leave Application", "reference_name": name, "content": "Enjoy"},
			fields=["comment_type", "comment_email"],
		)
		self.assertEqual([(c.comment_type, c.comment_email) for c in comments], [("Info", MANAGER_USER)])

	def test_approve_notifies_employee(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		approvals.act("leave", name, "approve")
		messages = frappe.get_all(
			"PWA Notification",
			{"reference_document_name": name, "to_user": EMPLOYEE_USER},
			pluck="message",
		)
		self.assertTrue(any("has been" in m and "Approved" in m for m in messages), messages)

	def test_reject_with_reason(self):
		name = self._apply()
		before = self._balance()
		frappe.set_user(MANAGER_USER)
		r = approvals.act("leave", name, "reject", reason="Busy week")
		self.assertEqual(r, {"name": name, "status": "Rejected", "docstatus": 1})
		frappe.set_user("Administrator")
		self.assertEqual(self._balance(), before)
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{
					"reference_doctype": "Leave Application",
					"reference_name": name,
					"comment_type": "Comment",
					"content": "Busy week",
				},
			)
		)

	def test_reject_without_reason_rejected(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		for reason in ("", "   "):
			with self.assertRaises(frappe.ValidationError) as ctx:
				approvals.act("leave", name, "reject", reason=reason)
			self.assertIn("Please give a reason for rejecting.", str(ctx.exception))
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.ValidationError) as ctx:
			approvals.act("leave", name, "reject")
		self.assertIn("يرجى ذكر سبب الرفض.", str(ctx.exception))
		frappe.local.lang = "en"
		frappe.set_user("Administrator")
		row = frappe.db.get_value("Leave Application", name, ["status", "docstatus"], as_dict=True)
		self.assertEqual((row.status, row.docstatus), ("Open", 0))

	def test_unknown_decision_rejected(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		for decision in ("", "Approved", "maybe"):
			with self.assertRaises(frappe.ValidationError):
				approvals.act("leave", name, decision)
		self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Open")

	def test_act_twice_rejected(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		approvals.act("leave", name, "approve")
		with self.assertRaises(frappe.ValidationError) as ctx:
			approvals.act("leave", name, "reject", reason="Changed my mind")
		self.assertIn("This request is no longer open.", str(ctx.exception))

	def test_withdrawn_cannot_be_approved(self):
		name = self._apply()
		leave.withdraw(name)
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			approvals.act("leave", name, "approve")

	# --- authorisation

	def test_other_leave_approver_rejected(self):
		"""A user with the Leave Approver role who is not this request's approver: no detail, no action."""
		name = self._apply()
		frappe.set_user(OTHER_APPROVER)
		for call in (
			lambda: approvals.act("leave", name, "approve"),
			lambda: approvals.get("leave", name),
			lambda: requests.get("leave", name),
		):
			with self.assertRaises(frappe.PermissionError):
				call()
		with self.assertRaises(frappe.PermissionError) as ctx:
			approvals.act("leave", name, "approve")
		self.assertIn("You are not the approver for this request.", str(ctx.exception))
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.PermissionError) as ctx:
			approvals.act("leave", name, "approve")
		self.assertIn("لست المعتمد لهذا الطلب.", str(ctx.exception))
		frappe.local.lang = "en"
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Open")

	def test_employee_cannot_approve_own_via_api(self):
		name = self._apply()
		with self.assertRaises(frappe.PermissionError):
			approvals.act("leave", name, "approve")
		with self.assertRaises(frappe.PermissionError):
			approvals.get("leave", name)

	def test_unknown_name_rejected(self):
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.PermissionError):
			approvals.act("leave", "HR-LAP-NOPE-00001", "approve")
		with self.assertRaises(frappe.PermissionError):
			approvals.get("leave", "HR-LAP-NOPE-00001")

	def test_self_approval_blocked_when_setting_on(self):
		self._route_manager_to_himself()
		name = self._manager_own_application()
		frappe.db.set_single_value("HR Settings", "prevent_self_leave_approval", 1)
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.PermissionError) as ctx:
			approvals.act("leave", name, "approve")
		self.assertIn("You cannot approve your own request.", str(ctx.exception))
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.PermissionError) as ctx:
			approvals.act("leave", name, "approve")
		self.assertIn("لا يمكنك اعتماد طلبك.", str(ctx.exception))
		frappe.local.lang = "en"
		self.assertEqual(approvals.get("leave", name)["actions"], ["reject"])
		self.assertEqual(approvals.get("leave", name)["action_details"], [REJECT_DETAIL])
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Open")

	def test_self_reject_allowed_when_setting_on(self):
		"""As in HRMS, the setting only stops approving your own leave; rejecting it is allowed."""
		self._route_manager_to_himself()
		name = self._manager_own_application()
		frappe.db.set_single_value("HR Settings", "prevent_self_leave_approval", 1)
		frappe.set_user(MANAGER_USER)
		r = approvals.act("leave", name, "reject", reason="Plans changed")
		self.assertEqual(r["status"], "Rejected")

	def test_self_approval_detected_by_user_not_only_session_employee(self):
		"""The applicant's user is the caller even when that Employee is not the session employee."""
		self._route_manager_to_himself()
		name = self._manager_own_application()
		frappe.db.set_single_value("HR Settings", "prevent_self_leave_approval", 1)
		frappe.db.set_value("Employee", self.seed["manager"], "status", "Inactive")
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.PermissionError) as ctx:
			approvals.act("leave", name, "approve")
		self.assertIn("You cannot approve your own request.", str(ctx.exception))

	def test_self_approval_allowed_when_setting_off(self):
		self._route_manager_to_himself()
		name = self._manager_own_application()
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.act("leave", name, "approve")["status"], "Approved")

	def test_hr_manager_can_approve_any(self):
		name = self._apply()
		frappe.set_user(HR_MANAGER)
		self.assertEqual(approvals.get("leave", name)["actions"], ["approve", "reject"])
		r = approvals.act("leave", name, "approve")
		self.assertEqual(r, {"name": name, "status": "Approved", "docstatus": 1})

	# --- forged routing (leave_approver is permlevel 0 and writable by the Employee role)

	def _assert_reroute_rejected(self, name, user):
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc("Leave Application", name)
		doc.leave_approver = user
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.save()
		self.assertIn("Please choose one of your assigned leave approvers.", str(ctx.exception))
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", name, "leave_approver"), MANAGER_USER)

	def _assert_forged_route_cannot_act(self, name, user):
		self._forge_route(name, user)
		frappe.set_user(user)
		self.assertEqual(approvals.list(), [])
		for call in (
			lambda: approvals.act("leave", name, "approve"),
			lambda: approvals.get("leave", name),
		):
			with self.assertRaises(frappe.PermissionError) as ctx:
				call()
			self.assertIn("You are not the approver for this request.", str(ctx.exception))
		frappe.set_user("Administrator")
		row = frappe.db.get_value("Leave Application", name, ["status", "docstatus"], as_dict=True)
		self.assertEqual((row.status, row.docstatus), ("Open", 0))
		self.assertFalse(frappe.db.exists("Leave Ledger Entry", {"transaction_name": name}))

	def test_reroute_to_self_rejected(self):
		name = self._apply()
		self._assert_reroute_rejected(name, EMPLOYEE_USER)
		self._assert_forged_route_cannot_act(name, EMPLOYEE_USER)

	def test_reroute_to_colleague_without_role_rejected(self):
		name = self._apply()
		self._assert_reroute_rejected(name, COLLEAGUE)
		self._assert_forged_route_cannot_act(name, COLLEAGUE)

	def test_reroute_to_unassigned_leave_approver_rejected(self):
		"""hr_api's identity check is the effective gate: the forged approver would pass frappe's
		submit check (Leave Approver role, or HRMS's automatic DocShare)."""
		name = self._apply()
		self._assert_reroute_rejected(name, OTHER_APPROVER)
		self._assert_forged_route_cannot_act(name, OTHER_APPROVER)

	def test_reroute_message_in_arabic(self):
		name = self._apply()
		doc = frappe.get_doc("Leave Application", name)
		doc.leave_approver = EMPLOYEE_USER
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.save()
		self.assertIn("يرجى اختيار أحد معتمدي الإجازات المعيّنين لك.", str(ctx.exception))

	def test_hr_manager_may_reassign_approver(self):
		name = self._apply()
		frappe.set_user(HR_MANAGER)
		doc = frappe.get_doc("Leave Application", name)
		doc.leave_approver = OTHER_APPROVER
		doc.save()
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", name, "leave_approver"), OTHER_APPROVER)

	def test_department_approver_can_be_chosen_and_approve(self):
		self._department_approver(OTHER_APPROVER)
		name = self._apply()
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc("Leave Application", name)
		doc.leave_approver = OTHER_APPROVER
		doc.save()
		frappe.set_user(OTHER_APPROVER)
		self.assertEqual([r["name"] for r in approvals.list()], [name])
		self.assertEqual(approvals.act("leave", name, "approve")["status"], "Approved")

	def test_department_approver_may_act_on_request_routed_to_colleague(self):
		self._department_approver(OTHER_APPROVER)
		name = self._apply()  # routed to salim, fatma's Employee.leave_approver
		frappe.set_user(OTHER_APPROVER)
		self.assertEqual(approvals.list(), [])  # not routed to khalid: not in his queue
		self.assertEqual(approvals.act("leave", name, "reject", reason="Busy week")["status"], "Rejected")

	def test_assigned_approver_without_leave_approver_role_rejected(self):
		"""Being listed as an approver is not enough: non-HR users also need the Leave Approver role."""
		self._department_approver(COLLEAGUE)
		name = self._apply()
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc("Leave Application", name)
		doc.leave_approver = COLLEAGUE
		doc.save()  # a legitimate routing
		frappe.set_user(COLLEAGUE)
		self.assertEqual(approvals.list(), [])
		with self.assertRaises(frappe.PermissionError):
			approvals.act("leave", name, "approve")

	def test_reason_too_long(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError) as ctx:
			approvals.act("leave", name, "reject", reason="x" * 1001)
		self.assertIn("Reason is too long.", str(ctx.exception))
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.ValidationError) as ctx:
			approvals.act("leave", name, "approve", reason="x" * 1001)
		self.assertIn("السبب طويل جدًا.", str(ctx.exception))
		frappe.local.lang = "en"
		self.assertEqual(approvals.act("leave", name, "approve", reason="x" * 1000)["status"], "Approved")

	# --- get

	def test_get_detail_balance_overlaps_and_actions(self):
		name = self._apply(start=0, end=1)
		team_mate = self._manager_own_application()  # salim on day 3: same approver, no overlap
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Leave Application", team_mate, {"from_date": self._day(1), "to_date": self._day(2)}
		)
		original = frappe.db.get_value("Employee", self.seed["manager"], "leave_approver")
		frappe.db.set_value("Employee", self.seed["manager"], "leave_approver", MANAGER_USER)
		try:
			frappe.set_user(MANAGER_USER)
			r = approvals.get("leave", name)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value("Employee", self.seed["manager"], "leave_approver", original)
		self.assertEqual(set(r), DETAIL_KEYS)
		self.assertEqual((r["decidable_in_app"], r["not_decidable_reason"]), (True, None))
		self.assertEqual(r["name"], name)
		self.assertEqual(r["employee_name"], "Fatma Al-Balushi")
		self.assertEqual(r["status"], "Open")
		self.assertEqual(r["reason"], "Family visit")
		self.assertIs(r["can_withdraw"], False)
		self.assertEqual(r["employee_balance"], self._balance())
		self.assertEqual(r["actions"], ["approve", "reject"])
		self.assertEqual(r["action_details"], [APPROVE_DETAIL, REJECT_DETAIL])
		self.assertEqual(
			r["team_overlaps"],
			[
				{
					"employee_name": "Salim Al-Harthy",
					"from_date": self._day(1),
					"to_date": self._day(2),
					"status": "Open",
				}
			],
		)

	def test_get_overlaps_ignore_other_teams_and_other_dates(self):
		name = self._apply(start=0, end=0)
		other = self._manager_own_application()  # salim's Employee is not in salim's team
		frappe.set_user("Administrator")
		self.assertNotEqual(
			frappe.db.get_value("Employee", self.seed["manager"], "leave_approver"), MANAGER_USER
		)
		frappe.db.set_value("Leave Application", other, {"from_date": self._day(0), "to_date": self._day(0)})
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.get("leave", name)["team_overlaps"], [])

	def test_action_details_labels_follow_the_language(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		frappe.local.lang = "ar"
		try:
			details = approvals.get("leave", name)["action_details"]
		finally:
			frappe.local.lang = "en"
		self.assertEqual(
			details,
			[
				{"action": "approve", "label": "اعتماد", "is_rejection": False},
				{"action": "reject", "label": "رفض", "is_rejection": True},
			],
		)

	def test_get_lwp_balance_is_none_and_closed_has_no_actions(self):
		name = self._apply(leave_type=LWP)
		frappe.set_user(MANAGER_USER)
		self.assertIsNone(approvals.get("leave", name)["employee_balance"])
		approvals.act("leave", name, "approve")
		self.assertEqual(approvals.get("leave", name)["actions"], [])
		self.assertEqual(approvals.get("leave", name)["action_details"], [])

	def test_timeline_after_approval(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		approvals.act("leave", name, "reject", reason="Busy week")
		frappe.set_user(EMPLOYEE_USER)
		timeline = requests.get("leave", name)["timeline"]
		actions = [t["action"] for t in timeline]
		self.assertEqual(actions[0], "Request created")
		self.assertIn("Request rejected", actions)
		self.assertIn("Busy week", actions)
		by = {t["action"]: t["by"] for t in timeline}
		self.assertEqual(by["Request rejected"], "Salim Al-Harthy")
		self.assertEqual(by["Busy week"], "Salim Al-Harthy")

	# --- frappe's own permission checks (the app never offers what frappe refuses)

	def test_department_approver_hidden_by_user_permission_gets_no_actions(self):
		"""khalid is a legitimate (department) approver, but the request is routed (and shared) to
		salim, and khalid's Employee User Permission hides fatma's requests: frappe would refuse
		his submit, so hr_api offers nothing and refuses the decision itself."""
		self._department_approver(OTHER_APPROVER)
		frappe.set_user("Administrator")
		_make_employee(OTHER_APPROVER, "Khalid", self.seed["company"])
		name = self._apply()
		frappe.set_user(OTHER_APPROVER)
		self.assertFalse(frappe.has_permission("Leave Application", "submit", doc=name))
		detail = approvals.get("leave", name)  # still readable: he is a legitimate approver
		self.assertEqual(detail["actions"], [])
		self.assertEqual(detail["action_details"], [])
		self.assertIsNone(detail["employee_balance"])  # HRMS will not show it to him
		for decision, reason in (("approve", ""), ("reject", "Busy week")):
			with self.assertRaises(frappe.PermissionError) as ctx:
				approvals.act("leave", name, decision, reason=reason)
			self.assertIn(NO_ACCESS_MESSAGE, str(ctx.exception))
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.PermissionError) as ctx:
			approvals.act("leave", name, "approve")
		self.assertIn("صلاحياتك لا تسمح لك بالبت في هذا الطلب.", str(ctx.exception))
		frappe.local.lang = "en"
		frappe.set_user("Administrator")
		row = frappe.db.get_value("Leave Application", name, ["status", "docstatus"], as_dict=True)
		self.assertEqual((row.status, row.docstatus), ("Open", 0))
		frappe.set_user(MANAGER_USER)  # the routed approver is shared the document
		self.assertEqual(approvals.get("leave", name)["actions"], ["approve", "reject"])

	# --- a withdrawn request is final outside HR

	def test_withdrawn_draft_cannot_be_revived_outside_hr(self):
		"""Leave Approver holds permlevel-1 write on status and submit: without the guard, setting a
		withdrawn draft back to Approved and submitting it (desk "Submit") would consume the leave."""
		name = self._apply()
		leave.withdraw(name)
		for user in (MANAGER_USER, OTHER_APPROVER):
			for action in ("submit", "save"):
				with self.subTest(user=user, action=action):
					frappe.set_user(user)
					doc = frappe.get_doc("Leave Application", name)
					doc.status = "Approved"
					with self.assertRaises((frappe.ValidationError, frappe.PermissionError)) as ctx:
						getattr(doc, action)()
					if isinstance(ctx.exception, frappe.ValidationError):
						self.assertIn(WITHDRAWN_MESSAGE, str(ctx.exception))
		frappe.set_user(MANAGER_USER)
		doc = frappe.get_doc("Leave Application", name)
		doc.status = "Approved"
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.submit()  # salim is shared submit: the guard is what stops him
		self.assertIn(WITHDRAWN_MESSAGE, str(ctx.exception))
		frappe.local.lang = "ar"
		doc = frappe.get_doc("Leave Application", name)
		doc.status = "Approved"
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.submit()
		self.assertIn("تم سحب هذا الطلب ولم يعد من الممكن تعديله.", str(ctx.exception))
		frappe.local.lang = "en"
		frappe.set_user("Administrator")
		row = frappe.db.get_value("Leave Application", name, ["status", "docstatus"], as_dict=True)
		self.assertEqual((row.status, row.docstatus), ("Cancelled", 0))
		self.assertFalse(frappe.db.exists("Leave Ledger Entry", {"transaction_name": name}))
		frappe.set_user(HR_MANAGER)  # HR may still correct a withdrawn draft
		doc = frappe.get_doc("Leave Application", name)
		doc.description = "Corrected by HR"
		doc.save()
		self.assertEqual(frappe.db.get_value("Leave Application", name, "description"), "Corrected by HR")

	def test_withdrawn_request_offers_no_actions(self):
		name = self._apply()
		leave.withdraw(name)
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.get("leave", name)["actions"], [])

	# --- team overlaps belong to the caller

	def test_team_overlaps_are_the_callers_team(self):
		"""khalid approves fatma through her department; the request is routed to salim, whose own
		team (salim himself here) must not show up for khalid."""
		frappe.set_user("Administrator")
		dept = frappe.get_doc(
			{
				"doctype": "Department",
				"department_name": "HR API Team Dept",
				"company": self.seed["company"],
				"leave_approvers": [{"approver": OTHER_APPROVER}],
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Employee", self.seed["employee"], "department", dept.name)
		name = self._apply(start=0, end=1)
		team_mate = self._manager_own_application()
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Leave Application", team_mate, {"from_date": self._day(1), "to_date": self._day(1)}
		)
		frappe.db.set_value("Employee", self.seed["manager"], "leave_approver", MANAGER_USER)
		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			[o["employee_name"] for o in approvals.get("leave", name)["team_overlaps"]], ["Salim Al-Harthy"]
		)
		frappe.set_user(OTHER_APPROVER)
		self.assertEqual(approvals.get("leave", name)["team_overlaps"], [])
		frappe.set_user(HR_MANAGER)  # HR approves nobody here: no team
		self.assertEqual(approvals.get("leave", name)["team_overlaps"], [])

	# --- count

	def test_count_skips_the_query_for_users_who_cannot_approve(self):
		self._apply()
		calls = []
		real = frappe.get_all

		def spy(doctype, *args, **kwargs):
			calls.append(doctype)
			return real(doctype, *args, **kwargs)

		with patch.object(frappe, "get_all", spy):
			for user in (EMPLOYEE_USER, COLLEAGUE):
				frappe.set_user(user)
				self.assertEqual(approvals.count("leave"), 0)
			self.assertNotIn("Leave Application", calls)
			frappe.set_user(MANAGER_USER)
			self.assertEqual(approvals.count("leave"), 1)
			self.assertIn("Leave Application", calls)


class TestLeaveApproverIndex(IntegrationTestCase):
	"""Own class on purpose: DROP/ADD INDEX are DDL and commit the open transaction, so this class
	creates no test data that a commit could leak."""

	INDEX = "leave_approver_docstatus_index"

	def _has_index(self):
		return bool(frappe.db.has_index("tabLeave Application", self.INDEX))

	def _ensure_as_after_migrate(self):
		frappe.flags.in_migrate = True
		try:
			approvers.ensure_leave_approver_index()
		finally:
			frappe.flags.in_migrate = False

	def test_hooks_register_index(self):
		for hook in ("after_install", "after_migrate"):
			self.assertIn(
				"future.mobile.utils.approvers.ensure_leave_approver_index",
				frappe.get_hooks(hook, app_name="future"),
			)

	def test_ensure_recreates_dropped_index(self):
		self.addCleanup(self._ensure_as_after_migrate)
		frappe.db.sql_ddl(f"ALTER TABLE `tabLeave Application` DROP INDEX IF EXISTS `{self.INDEX}`")
		self.assertFalse(self._has_index())
		self._ensure_as_after_migrate()
		self.assertTrue(self._has_index())
		self._ensure_as_after_migrate()  # idempotent
		self.assertTrue(self._has_index())
		columns = frappe.db.sql(
			"select column_name from information_schema.statistics where table_schema = database() "
			"and table_name = 'tabLeave Application' and index_name = %s order by seq_in_index",
			self.INDEX,
			pluck=True,
		)
		self.assertEqual(columns, ["leave_approver", "docstatus"])


class TestApprovalsWorkflow(IntegrationTestCase):
	"""With an active Workflow on Leave Application, decisions are workflow actions. Here the
	workflow's state field is `status` itself; TestApprovalsWorkflowStateField runs every test
	again with a separate `workflow_state` field (the usual setup)."""

	STATE_FIELD = "status"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)
		_ensure_user(OTHER_APPROVER, "Khalid", ["Employee", "Leave Approver"])
		cls._fatma_department = frappe.db.get_value("Employee", cls.seed["employee"], "department")

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		_drop_workflow()
		_drop_employee(OTHER_APPROVER)
		frappe.delete_doc("User", OTHER_APPROVER, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		TestApprovals._clean(self)
		self._make_workflow()

	def tearDown(self):
		frappe.set_user("Administrator")
		_drop_workflow()
		TestApprovals._clean(self)
		_drop_employee(OTHER_APPROVER)
		frappe.db.delete("Department Approver", {"approver": OTHER_APPROVER})
		frappe.db.set_value("Employee", self.seed["employee"], "department", self._fatma_department)

	def _states(self):
		"""(state, doc_status, status it sets) per workflow shape."""
		if self.STATE_FIELD == "status":
			return [("Open", "0", None), ("Approved", "1", None), ("Rejected", "1", None)]
		return [("Pending", "0", None), ("Approved", "1", "Approved"), ("Rejected", "1", "Rejected")]

	def _make_workflow(self):
		states = self._states()
		for state, _docstatus, _status in states:
			if not frappe.db.exists("Workflow State", state):
				frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": state}).insert(
					ignore_permissions=True
				)
		for action in ("Approve", "Reject"):
			if not frappe.db.exists("Workflow Action Master", action):
				frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": action}).insert(
					ignore_permissions=True
				)
		first = states[0][0]
		frappe.get_doc(
			{
				"doctype": "Workflow",
				"workflow_name": WORKFLOW,
				"document_type": "Leave Application",
				"workflow_state_field": self.STATE_FIELD,
				"is_active": 1,
				"send_email_alert": 0,
				"states": [
					{
						"state": state,
						"doc_status": docstatus,
						"allow_edit": "Employee" if docstatus == "0" else "Leave Approver",
						**({"update_field": "status", "update_value": status} if status else {}),
					}
					for state, docstatus, status in states
				],
				"transitions": [
					{
						"state": first,
						"action": "Approve",
						"next_state": "Approved",
						"allowed": "Leave Approver",
					},
					{
						"state": first,
						"action": "Reject",
						"next_state": "Rejected",
						"allowed": "Leave Approver",
					},
				],
			}
		).insert(ignore_permissions=True)
		frappe.cache.hdel("workflow", "Leave Application")

	def _apply(self):
		frappe.set_user(EMPLOYEE_USER)
		return leave.apply("Annual Leave", str(self.monday), str(add_days(self.monday, 1)))["name"]

	def _open_workflow_actions(self, name):
		return frappe.get_all(
			"Workflow Action",
			{"reference_doctype": "Leave Application", "reference_name": name, "status": "Open"},
			pluck="name",
		)

	def test_list_get_and_act_follow_the_workflow(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		self.assertEqual([r["name"] for r in approvals.list()], [name])
		self.assertEqual(bootstrap.get()["approvals_count"], 1)
		self.assertEqual(sorted(approvals.get("leave", name)["actions"]), ["Approve", "Reject"])
		self.assertEqual(
			sorted(approvals.get("leave", name)["action_details"], key=lambda d: d["action"]),
			[
				{"action": "Approve", "label": "Approve", "is_rejection": False},
				{"action": "Reject", "label": "Reject", "is_rejection": True},
			],
		)
		frappe.local.lang = "ar"
		try:
			labels = {d["action"]: d["label"] for d in approvals.get("leave", name)["action_details"]}
		finally:
			frappe.local.lang = "en"
		self.assertEqual(labels, {"Approve": "اعتماد", "Reject": "رفض"})
		with self.assertRaises(frappe.ValidationError):
			approvals.act("leave", name, "approve")  # not an action of this workflow
		r = approvals.act("leave", name, "Approve")
		self.assertEqual(r, {"name": name, "status": "Approved", "docstatus": 1})
		self.assertEqual(approvals.list(), [])
		with self.assertRaises(frappe.ValidationError) as ctx:
			approvals.act("leave", name, "Approve")
		self.assertIn("This request is no longer open.", str(ctx.exception))

	def test_workflow_reject_requires_reason(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			approvals.act("leave", name, "Reject")
		r = approvals.act("leave", name, "Reject", reason="Busy week")
		self.assertEqual(r["status"], "Rejected")

	def test_workflow_still_checks_the_approver(self):
		name = self._apply()
		frappe.set_user(OTHER_APPROVER)
		self.assertEqual(approvals.list(), [])
		with self.assertRaises(frappe.PermissionError):
			approvals.act("leave", name, "Approve")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Open")

	def test_withdraw_is_final_under_workflow(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		self.assertEqual([r["name"] for r in approvals.list()], [name])
		frappe.set_user("Administrator")
		self.assertTrue(self._open_workflow_actions(name))  # frappe's desk approval list

		frappe.set_user(EMPLOYEE_USER)
		self.assertIs(requests.get("leave", name)["can_withdraw"], True)
		self.assertEqual(leave.withdraw(name), {"name": name, "status": "Cancelled"})
		self.assertIs(requests.get("leave", name)["can_withdraw"], False)

		frappe.set_user("Administrator")
		row = frappe.db.get_value("Leave Application", name, ["status", "docstatus"], as_dict=True)
		self.assertEqual((row.status, row.docstatus), ("Cancelled", 0))
		self.assertEqual(self._open_workflow_actions(name), [])

		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.list(), [])
		self.assertEqual(bootstrap.get()["approvals_count"], 0)
		self.assertEqual(approvals.get("leave", name)["actions"], [])
		self.assertEqual(approvals.get("leave", name)["action_details"], [])
		for action in ("Approve", "Reject"):
			with self.assertRaises(frappe.ValidationError) as ctx:
				approvals.act("leave", name, action, reason="Busy week")
			self.assertIn("This request is no longer open.", str(ctx.exception))
		# desk: the workflow action buttons go through apply_workflow
		with self.assertRaises(frappe.ValidationError):
			apply_workflow(frappe.get_doc("Leave Application", name).as_dict(), "Approve")

		frappe.set_user("Administrator")
		row = frappe.db.get_value("Leave Application", name, ["status", "docstatus"], as_dict=True)
		self.assertEqual((row.status, row.docstatus), ("Cancelled", 0))
		self.assertFalse(frappe.db.exists("Leave Ledger Entry", {"transaction_name": name}))

	def test_withdraw_twice_rejected_under_workflow(self):
		name = self._apply()
		leave.withdraw(name)
		with self.assertRaises(frappe.ValidationError) as ctx:
			leave.withdraw(name)
		self.assertIn("Only open requests can be withdrawn.", str(ctx.exception))

	def test_no_actions_when_frappe_would_refuse(self):
		"""A department approver whose User Permission hides the request: without the read check,
		get_transitions itself would make approvals.get fail with frappe's 403."""
		frappe.set_user("Administrator")
		dept = frappe.get_doc("Department", self._fatma_department)
		dept.append("leave_approvers", {"approver": OTHER_APPROVER})
		dept.save(ignore_permissions=True)
		_make_employee(OTHER_APPROVER, "Khalid", self.seed["company"])
		name = self._apply()
		frappe.set_user(OTHER_APPROVER)
		self.assertEqual(approvals.get("leave", name)["actions"], [])
		with self.assertRaises(frappe.PermissionError) as ctx:
			approvals.act("leave", name, "Approve")
		self.assertIn(NO_ACCESS_MESSAGE, str(ctx.exception))
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Open")


class TestApprovalsWorkflowStateField(TestApprovalsWorkflow):
	"""The same cases with a separate `workflow_state` field, whose final states set `status`.
	Withdrawing changes `status` only and leaves `workflow_state` pending, so every queue and
	decision path must look at `status` too."""

	STATE_FIELD = "workflow_state"

	@classmethod
	def setUpClass(cls):
		# The column is DDL (an implicit commit): add it before any test data exists, and drop it
		# again only after rolling the test data back.
		cls._added_field = not frappe.db.exists(
			"Custom Field", {"dt": "Leave Application", "fieldname": "workflow_state"}
		)
		if cls._added_field:
			frappe.get_doc(
				{
					"doctype": "Custom Field",
					"dt": "Leave Application",
					"fieldname": "workflow_state",
					"label": "Workflow State",
					"fieldtype": "Link",
					"options": "Workflow State",
					"hidden": 1,
					"allow_on_submit": 1,
					"no_copy": 1,
				}
			).insert(ignore_permissions=True)
			frappe.db.commit()
		super().setUpClass()

	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		_drop_workflow()
		if cls._added_field:
			frappe.delete_doc(
				"Custom Field", "Leave Application-workflow_state", force=1, ignore_permissions=True
			)
			frappe.db.sql_ddl("ALTER TABLE `tabLeave Application` DROP COLUMN IF EXISTS `workflow_state`")
			frappe.db.commit()
			frappe.clear_cache(doctype="Leave Application")
		super().tearDownClass()

	def test_withdrawn_draft_keeps_its_workflow_state(self):
		name = self._apply()
		leave.withdraw(name)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", name, "workflow_state"), "Pending")
