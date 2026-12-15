import re
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, now_datetime, nowdate
from hrms.hr.doctype.leave_application.leave_application import (
	InsufficientLeaveBalanceError,
	OverlapError,
)

from future.mobile.api.v1 import leave, requests
from future.mobile.custom_fields import ensure_property_setters
from future.mobile.tests.seed import run
from future.mobile.tests.test_checkin import _second_connection
from future.mobile.tests.test_leave import _free_week

EMPLOYEE_USER = "fatma@alnoor.test"
MANAGER_USER = "salim@alnoor.test"
OUTSIDER_USER = "noor.outsider@alnoor.test"
HR_USER = "huda.hr@alnoor.test"
OTHER_APPROVER = "khalid.approver@alnoor.test"
LWP = "Unpaid Test Leave"
DATETIME_RE = r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"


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


class TestLeaveRequests(IntegrationTestCase):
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
		_ensure_user(OUTSIDER_USER, "Noor", ["Employee"])
		_ensure_user(HR_USER, "Huda", ["Employee", "HR User"])

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._clean()

	def _clean(self):
		names = frappe.get_all(
			"Leave Application",
			{"employee": ("in", [self.seed["employee"], self.seed["manager"]])},
			pluck="name",
		)
		for name in names:
			frappe.db.delete("Comment", {"reference_doctype": "Leave Application", "reference_name": name})
			frappe.db.delete("Version", {"ref_doctype": "Leave Application", "docname": name})
			frappe.db.delete("Leave Application", name)

	def _day(self, offset):
		return str(add_days(self.monday, offset))

	def _apply(self, leave_type="Annual Leave", start=0, end=1, **kwargs):
		return leave.apply(leave_type, self._day(start), self._day(end), **kwargs)

	def _manager_application(self):
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.seed["manager"],
				"leave_type": LWP,
				"from_date": self._day(0),
				"to_date": self._day(0),
				"company": self.seed["company"],
				"posting_date": nowdate(),
			}
		).insert(ignore_permissions=True)
		frappe.set_user(EMPLOYEE_USER)
		return doc.name

	# --- whitelisting

	def test_http_methods(self):
		allowed = frappe.allowed_http_methods_for_whitelisted_func
		self.assertEqual(allowed[leave.apply], ["POST"])
		self.assertEqual(allowed[leave.withdraw], ["POST"])
		self.assertEqual(allowed[requests.mine], ["GET"])
		self.assertEqual(allowed[requests.get], ["GET"])

	# --- apply

	def test_apply_creates_open_application_with_approver(self):
		r = self._apply(reason="Family visit")
		self.assertEqual(set(r), {"name", "status", "total_leave_days", "names", "split"})
		self.assertEqual(r["status"], "Open")
		self.assertEqual(r["total_leave_days"], 2)
		doc = frappe.get_doc("Leave Application", r["name"])
		self.assertEqual(doc.employee, self.seed["employee"])
		self.assertEqual(doc.leave_approver, MANAGER_USER)
		self.assertEqual(doc.description, "Family visit")
		self.assertEqual(doc.docstatus, 0)
		self.assertEqual(doc.owner, EMPLOYEE_USER)

	def test_apply_half_day(self):
		r = self._apply(start=0, end=0, half_day=1, half_day_date=self._day(0))
		self.assertEqual(r["total_leave_days"], 0.5)

	def test_apply_reuses_preview_validation(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._apply(start=1, end=0)
		self.assertIn("To date cannot be before from date", str(ctx.exception))
		with self.assertRaises(frappe.ValidationError):
			leave.apply("Annual Leave", "", "")
		with self.assertRaises(frappe.ValidationError):
			self._apply(leave_type="Nope Leave")
		self.assertFalse(frappe.db.exists("Leave Application", {"employee": self.seed["employee"]}))

	def test_apply_overlap_rejected(self):
		self._apply(start=0, end=1)
		with self.assertRaises(OverlapError):
			self._apply(start=1, end=2)

	def test_apply_insufficient_balance(self):
		end = add_days(self.monday, 20)  # within _free_week's one-year window
		with self.assertRaises(InsufficientLeaveBalanceError):
			leave.apply("Sick Leave", str(self.monday), str(end))

	def test_apply_without_approver_when_mandatory_rejected(self):
		frappe.set_user("Administrator")
		mandatory = frappe.db.get_single_value("HR Settings", "leave_approver_mandatory_in_leave_application")
		frappe.db.set_value("Employee", self.seed["employee"], "leave_approver", None)
		frappe.db.set_single_value("HR Settings", "leave_approver_mandatory_in_leave_application", 1)
		frappe.set_user(EMPLOYEE_USER)
		try:
			with self.assertRaises(frappe.ValidationError) as ctx:
				self._apply()
			self.assertIn("No leave approver is set for you. Contact HR.", str(ctx.exception))
			frappe.local.lang = "ar"
			try:
				with self.assertRaises(frappe.ValidationError) as ctx:
					self._apply()
				self.assertIn("لم يتم تعيين معتمد إجازات لك. تواصل مع الموارد البشرية.", str(ctx.exception))
			finally:
				frappe.local.lang = "en"
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value("Employee", self.seed["employee"], "leave_approver", MANAGER_USER)
			frappe.db.set_single_value(
				"HR Settings", "leave_approver_mandatory_in_leave_application", mandatory
			)

	def test_apply_without_approver_when_optional_is_allowed(self):
		frappe.set_user("Administrator")
		mandatory = frappe.db.get_single_value("HR Settings", "leave_approver_mandatory_in_leave_application")
		frappe.db.set_value("Employee", self.seed["employee"], "leave_approver", None)
		frappe.db.set_single_value("HR Settings", "leave_approver_mandatory_in_leave_application", 0)
		frappe.set_user(EMPLOYEE_USER)
		try:
			r = self._apply()
			self.assertFalse(frappe.db.get_value("Leave Application", r["name"], "leave_approver"))
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value("Employee", self.seed["employee"], "leave_approver", MANAGER_USER)
			frappe.db.set_single_value(
				"HR Settings", "leave_approver_mandatory_in_leave_application", mandatory
			)

	def test_apply_two_half_days_on_one_date_allowed(self):
		"""The locked overlap check keeps HRMS's rule: two half days on the same date are fine,
		a third is not."""
		self._apply(start=0, end=0, half_day=1, half_day_date=self._day(0))
		self._apply(start=0, end=0, half_day=1, half_day_date=self._day(0))
		with self.assertRaises(OverlapError):
			self._apply(start=0, end=0, half_day=1, half_day_date=self._day(0))

	def test_apply_cannot_set_status(self):
		"""The endpoint has no status argument; the stored status is always Open."""
		r = self._apply()
		self.assertEqual(frappe.db.get_value("Leave Application", r["name"], "status"), "Open")

	# --- withdraw

	def test_withdraw_own_open_application_persists(self):
		name = self._apply()["name"]
		r = leave.withdraw(name)
		self.assertEqual(r, {"name": name, "status": "Cancelled"})
		frappe.set_user("Administrator")
		row = frappe.db.get_value("Leave Application", name, ["status", "docstatus"], as_dict=True)
		self.assertEqual(row.status, "Cancelled")
		self.assertEqual(row.docstatus, 0)
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{
					"reference_doctype": "Leave Application",
					"reference_name": name,
					"content": "Withdrawn by employee",
				},
			)
		)

	def test_withdrawn_application_no_longer_blocks_overlap(self):
		name = self._apply(start=0, end=1)["name"]
		leave.withdraw(name)
		r = self._apply(start=0, end=1)
		self.assertEqual(r["status"], "Open")

	def test_withdraw_frees_pending_balance(self):
		name = self._apply(start=0, end=1)["name"]
		# balances() reports the allocation period of today; late in December the free week is in
		# next year's, so ask as of the leave's own dates.
		with patch("future.mobile.api.v1.leave.nowdate", return_value=self._day(0)):
			pending = {b["leave_type"]: b["pending"] for b in leave.balances()}
			self.assertEqual(pending["Annual Leave"], 2)
			leave.withdraw(name)
			pending = {b["leave_type"]: b["pending"] for b in leave.balances()}
			self.assertEqual(pending["Annual Leave"], 0)

	def test_withdraw_someone_elses_rejected(self):
		name = self._manager_application()
		with self.assertRaises(frappe.PermissionError):
			leave.withdraw(name)
		self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Open")

	def test_withdraw_unknown_name_rejected(self):
		with self.assertRaises(frappe.PermissionError):
			leave.withdraw("HR-LAP-NOPE-00001")

	def test_withdraw_approved_rejected(self):
		name = self._apply()["name"]
		frappe.db.set_value("Leave Application", name, "status", "Approved")
		with self.assertRaises(frappe.ValidationError) as ctx:
			leave.withdraw(name)
		self.assertIn("Only open requests can be withdrawn.", str(ctx.exception))
		self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Approved")

	def test_withdraw_submitted_rejected(self):
		name = self._apply()["name"]
		frappe.db.set_value("Leave Application", name, "docstatus", 1)
		with self.assertRaises(frappe.ValidationError):
			leave.withdraw(name)

	def test_withdraw_twice_rejected(self):
		name = self._apply()["name"]
		leave.withdraw(name)
		with self.assertRaises(frappe.ValidationError):
			leave.withdraw(name)

	def test_withdraw_backdated_open_application_when_backdating_restricted(self):
		"""Withdrawing only removes leave, so creation-time checks (here: backdating) must not block it."""
		today = getdate(nowdate())
		past = add_days(today, -7)  # last year in early January: leave without pay needs no allocation
		# skip weekly offs, days the seed already marked attendance for (the previous month) and
		# days in a submitted salary slip (the seeded payslip months), where HRMS refuses leave without pay
		while (
			getdate(past).weekday() in (4, 5)
			or frappe.db.exists(
				"Attendance", {"employee": self.seed["employee"], "attendance_date": past, "docstatus": 1}
			)
			or frappe.db.exists(
				"Salary Slip",
				{
					"employee": self.seed["employee"],
					"docstatus": 1,
					"start_date": ["<=", past],
					"end_date": [">=", past],
				},
			)
		):
			past = add_days(past, -1)
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.seed["employee"],
				"leave_type": LWP,
				"from_date": past,
				"to_date": past,
				"company": self.seed["company"],
				"posting_date": nowdate(),
			}
		).insert(ignore_permissions=True)
		restricted = frappe.db.get_single_value("HR Settings", "restrict_backdated_leave_application")
		frappe.db.set_single_value("HR Settings", "restrict_backdated_leave_application", 1)
		frappe.set_user(EMPLOYEE_USER)
		try:
			self.assertEqual(leave.withdraw(doc.name)["status"], "Cancelled")
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_single_value("HR Settings", "restrict_backdated_leave_application", restricted)

	def test_withdraw_arabic_messages(self):
		other = self._manager_application()
		name = self._apply()["name"]
		frappe.db.set_value("Leave Application", name, "status", "Approved")
		frappe.local.lang = "ar"
		try:
			with self.assertRaises(frappe.PermissionError) as ctx:
				leave.withdraw(other)
			self.assertIn("يمكنك سحب طلباتك فقط.", str(ctx.exception))
			with self.assertRaises(frappe.ValidationError) as ctx:
				leave.withdraw(name)
			self.assertIn("يمكن سحب الطلبات المفتوحة فقط.", str(ctx.exception))
		finally:
			frappe.local.lang = "en"

	# --- requests.mine

	def test_mine_lists_only_own(self):
		other = self._manager_application()
		own = self._apply()["name"]
		rows = requests.mine()
		self.assertEqual([r["name"] for r in rows], [own])
		self.assertNotIn(other, [r["name"] for r in rows])
		row = rows[0]
		self.assertEqual(
			set(row),
			{
				"name",
				"kind",
				"title",
				"from_date",
				"to_date",
				"days",
				"status",
				"posting_date",
				"pending_with",
			},
		)
		self.assertEqual(row["kind"], "leave")
		self.assertEqual(row["title"], "Annual Leave")
		self.assertEqual(row["from_date"], self._day(0))
		self.assertEqual(row["to_date"], self._day(1))
		self.assertEqual(row["days"], 2)
		self.assertEqual(row["status"], "Open")
		self.assertEqual(
			row["posting_date"], str(frappe.db.get_value("Leave Application", row["name"], "posting_date"))
		)

	def test_mine_status_filter_and_newest_first(self):
		first = self._apply(start=0, end=0)["name"]
		second = self._apply(start=1, end=1)["name"]
		third = self._apply(start=2, end=2)["name"]
		leave.withdraw(second)
		self.assertEqual([r["name"] for r in requests.mine()], [third, second, first])
		self.assertEqual([r["name"] for r in requests.mine(status="Open")], [third, first])
		self.assertEqual([r["name"] for r in requests.mine(status="Cancelled")], [second])
		self.assertEqual(requests.mine(status="Approved"), [])
		with self.assertRaises(frappe.ValidationError):
			requests.mine(status="Bogus")

	def test_mine_paging(self):
		names = [self._apply(start=i, end=i)["name"] for i in range(3)]
		page = requests.mine(start=1, page_length=1)
		self.assertEqual([r["name"] for r in page], [names[1]])
		self.assertEqual(len(requests.mine(page_length=500)), 3)
		self.assertEqual(len(requests.mine(start=-5, page_length=0)), 1)

	def test_mine_page_length_is_capped(self):
		self.assertEqual(requests._page_length(500), 100)
		self.assertEqual(requests._page_length("abc"), 20)
		self.assertEqual(requests._page_length(0), 1)

	def test_mine_unsupported_kind(self):
		for call in (lambda: requests.mine(kind="overtime"), lambda: requests.get("overtime", "X")):
			with self.assertRaises(frappe.ValidationError) as ctx:
				call()
			self.assertIn("Unsupported request type.", str(ctx.exception))
		frappe.local.lang = "ar"
		try:
			with self.assertRaises(frappe.ValidationError) as ctx:
				requests.mine(kind="overtime")
			self.assertIn("نوع طلب غير مدعوم.", str(ctx.exception))
		finally:
			frappe.local.lang = "en"

	# --- requests.get

	def test_get_own_detail_with_timeline(self):
		name = self._apply(reason="Family visit")["name"]
		leave.withdraw(name)
		other = self._manager_application()
		frappe.set_user("Administrator")
		frappe.get_doc("Leave Application", other).add_comment("Comment", "Not for fatma")
		frappe.set_user(EMPLOYEE_USER)

		r = requests.get("leave", name)
		self.assertEqual(r["name"], name)
		self.assertEqual(r["kind"], "leave")
		self.assertEqual(r["leave_type"], "Annual Leave")
		self.assertEqual(r["from_date"], self._day(0))
		self.assertEqual(r["to_date"], self._day(1))
		self.assertEqual(r["days"], 2)
		self.assertEqual(r["status"], "Cancelled")
		self.assertEqual(r["reason"], "Family visit")
		self.assertEqual(r["approver"], {"user": MANAGER_USER, "full_name": "Salim Al-Harthy"})
		self.assertIs(r["can_withdraw"], False)

		timeline = r["timeline"]
		self.assertEqual(
			[t["action"] for t in timeline], ["Request created", "Request cancelled", "Withdrawn by employee"]
		)
		for t in timeline:
			self.assertEqual(set(t), {"action", "by", "at"})
			self.assertEqual(t["by"], "Fatma Al-Balushi")
			self.assertRegex(t["at"], DATETIME_RE)
		self.assertEqual([t["at"] for t in timeline], sorted(t["at"] for t in timeline))
		self.assertNotIn("Not for fatma", [t["action"] for t in timeline])

	def test_get_open_can_withdraw(self):
		name = self._apply()["name"]
		self.assertIs(requests.get("leave", name)["can_withdraw"], True)

	def test_get_timeline_arabic(self):
		name = self._apply()["name"]
		leave.withdraw(name)
		frappe.local.lang = "ar"
		try:
			actions = [t["action"] for t in requests.get("leave", name)["timeline"]]
		finally:
			frappe.local.lang = "en"
		self.assertEqual(actions, ["تم إنشاء الطلب", "تم إلغاء الطلب", "سحب الموظف الطلب"])

	def test_get_by_approver_and_hr_user(self):
		name = self._apply()["name"]
		for user in (MANAGER_USER, HR_USER):
			frappe.set_user(user)
			self.assertEqual(requests.get("leave", name)["name"], name)

	def test_get_by_unrelated_user_rejected(self):
		name = self._apply()["name"]
		frappe.set_user(OUTSIDER_USER)
		with self.assertRaises(frappe.PermissionError):
			requests.get("leave", name)

	def test_get_by_other_leave_approver_rejected(self):
		"""The Leave Approver role alone does not open a request routed to someone else."""
		name = self._apply()["name"]
		frappe.set_user("Administrator")
		_ensure_user(OTHER_APPROVER, "Khalid", ["Employee", "Leave Approver"])
		frappe.set_user(OTHER_APPROVER)
		with self.assertRaises(frappe.PermissionError):
			requests.get("leave", name)

	def test_get_timeline_does_not_translate_user_comments(self):
		name = self._apply()["name"]
		frappe.set_user(MANAGER_USER)
		frappe.get_doc("Leave Application", name).add_comment("Comment", "Request created")
		frappe.set_user(EMPLOYEE_USER)
		frappe.local.lang = "ar"
		try:
			actions = [t["action"] for t in requests.get("leave", name)["timeline"]]
		finally:
			frappe.local.lang = "en"
		self.assertEqual(actions, ["تم إنشاء الطلب", "Request created"])

	def test_get_timeline_never_shows_raw_emails(self):
		name = self._apply()["name"]
		frappe.set_user("Administrator")
		comment = frappe.get_doc("Leave Application", name).add_comment("Comment", "From outside")
		frappe.db.set_value(
			"Comment", comment.name, {"comment_email": "ghost@nowhere.test", "owner": "ghost@nowhere.test"}
		)
		frappe.set_user(EMPLOYEE_USER)
		timeline = requests.get("leave", name)["timeline"]
		by = {t["action"]: t["by"] for t in timeline}
		self.assertEqual(by["From outside"], "Unknown")
		self.assertNotIn("@", "".join(t["by"] for t in timeline))
		frappe.local.lang = "ar"
		try:
			by = {t["action"]: t["by"] for t in requests.get("leave", name)["timeline"]}
		finally:
			frappe.local.lang = "en"
		self.assertEqual(by["From outside"], "غير معروف")

	def test_get_others_application_rejected_for_employee(self):
		other = self._manager_application()
		with self.assertRaises(frappe.PermissionError):
			requests.get("leave", other)

	def test_get_unknown_name_rejected(self):
		with self.assertRaises(frappe.PermissionError):
			requests.get("leave", "HR-LAP-NOPE-00001")

	def test_get_dates_are_strings(self):
		name = self._apply()["name"]
		r = requests.get("leave", name)
		for key in ("from_date", "to_date", "posting_date"):
			self.assertTrue(re.match(r"^\d{4}-\d{2}-\d{2}$", r[key]), key)


class TestLeaveApplyRace(IntegrationTestCase):
	"""Own class: the race needs a rollback, which must not undo another class's set-up."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)

	def _day(self, offset):
		return str(add_days(self.monday, offset))

	def test_concurrent_apply_committed_after_snapshot_is_seen(self):
		"""A double tap: another request commits an overlapping draft after this transaction's
		snapshot was taken (REPEATABLE READ). HRMS's plain-read overlap check cannot see it; apply
		must still refuse, so the employee ends up with one draft."""
		employee = self.seed["employee"]
		name = "hr-api-test-race-" + frappe.generate_hash(length=8)
		frappe.db.rollback()  # drop setUp's locks so the other connection can insert
		frappe.set_user(EMPLOYEE_USER)
		frappe.db.sql("select name from `tabLeave Application` where employee=%s", employee)  # snapshot
		other = _second_connection()
		try:
			other.sql(  # backticks: TO_DATE is a function name since MariaDB 12
				"""insert into `tabLeave Application`
				(`name`, `employee`, `leave_type`, `from_date`, `to_date`, `total_leave_days`, `status`,
				`docstatus`, `company`, `posting_date`, `creation`, `modified`, `owner`, `modified_by`)
				values (%s, %s, 'Annual Leave', %s, %s, 2, 'Open', 0, %s, %s, %s, %s, %s, %s)""",
				(
					name,
					employee,
					self._day(0),
					self._day(1),
					self.seed["company"],
					nowdate(),
					now_datetime(),
					now_datetime(),
					EMPLOYEE_USER,
					EMPLOYEE_USER,
				),
			)
			other.commit()
			# The snapshot really is blind to it: what HRMS's own check would see.
			self.assertFalse(frappe.db.sql("select name from `tabLeave Application` where name=%s", name))
			with self.assertRaises(OverlapError):
				leave.apply("Annual Leave", self._day(0), self._day(1))
		finally:
			frappe.db.rollback()  # release the locks before the other connection deletes
			other.sql("delete from `tabLeave Application` where name=%s", name)
			other.commit()
			other.close()
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Leave Application", {"employee": employee}))
