"""Plan 5 Task 1: PWA Notifications classified at insert (N2) from rows made by real HRMS and
hr_api saves, announcements mirrored from Notification Log (N1), and own-rows permission (N4) with
HRMS's own paths (mark all read, unread count, inserts as another user) still working.

fatma applies; salim (her leave, shift and expense approver) or huda (HR User) decide."""

import itertools
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from hrms.api import get_unread_notifications_count, mark_all_notifications_as_read

from future.mobile.api.v1 import approvals, bootstrap, leave
from future.mobile.kinds import KINDS, kind_for_doctype
from future.mobile.notifications import events
from future.mobile.notifications.events import EVENTS, classify_message
from future.mobile.tests import test_approvals_attendance_shift as attendance_shift_tests
from future.mobile.tests import test_approvals_expense as expense_tests
from future.mobile.tests.seed import COMPANY, EMPLOYEE_USER, HR_USER, MANAGER_USER, run
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_leave import _free_week
from future.patches.mobile import classify_pwa_notifications as patch_module

PWA = "PWA Notification"
LOG = "Notification Log"
MARKER = "hr_api notification events test"
SUPPORT_USER = "sara.sysman@alnoor.test"  # System Manager, no Employee


def _events(doctype, name, to_user) -> list[str]:
	return frappe.get_all(
		PWA,
		{"reference_document_type": doctype, "reference_document_name": name, "to_user": to_user},
		pluck="hr_api_event",
		order_by="creation asc",
	)


def _new_message(employee_name, doctype, name):
	"""PWANotificationsMixin.notify_approver's shape."""
	return f"<strong>{employee_name}</strong> raised a new <strong>{doctype}</strong> for approval: {name}"


def _decided_message(doctype, name, status, by="Salim Al-Harthy"):
	"""PWANotificationsMixin.notify_approval_status's shape (and hr_api's attendance decision)."""
	return (
		f"<strong>Your</strong> <strong>{doctype}</strong> {name} has been "
		f"<strong>{status}</strong> by <strong>{by}</strong>"
	)


class TestClassification(IntegrationTestCase):
	def test_classify_shapes(self):
		for doctype in ("Leave Application", "Expense Claim", "Shift Request"):
			self.assertEqual(
				classify_message(_new_message("Fatma Al-Balushi", doctype, "X-0001")), "request_new"
			)
			self.assertEqual(
				classify_message(_decided_message(doctype, "X-0001", "Approved")), "request_approved"
			)
			self.assertEqual(
				classify_message(_decided_message(doctype, "X-0001", "Rejected")), "request_rejected"
			)
		self.assertEqual(
			classify_message(_decided_message("Attendance Request", "HR-ARQ-0001", "Approved", "Huda")),
			"request_approved",
		)
		self.assertEqual(
			classify_message(_decided_message("Attendance Request", "HR-ARQ-0001", "Rejected", "Huda")),
			"request_rejected",
		)
		for other in ("Hello", "", None, "has been Approved", "raised a new Leave Application"):
			self.assertEqual(classify_message(other), "other")
		self.assertEqual(
			EVENTS, ("request_new", "request_approved", "request_rejected", "announcement", "other")
		)

	def test_kind_for_doctype(self):
		self.assertEqual(kind_for_doctype("Leave Application").key, "leave")
		self.assertEqual(kind_for_doctype("Attendance Request").key, "attendance")
		self.assertEqual(kind_for_doctype("Shift Request").key, "shift")
		self.assertEqual(kind_for_doctype("Expense Claim").key, "expense")
		self.assertEqual(kind_for_doctype("Employee Advance").key, "advance")
		self.assertIs(kind_for_doctype("Expense Claim"), KINDS["expense"])
		for other in ("Company", "", None):
			self.assertIsNone(kind_for_doctype(other))

	def test_custom_fields(self):
		meta = frappe.get_meta(PWA)
		event = meta.get_field("hr_api_event")
		self.assertEqual(
			(event.fieldtype, event.options.split("\n"), event.read_only, event.in_standard_filter),
			("Select", ["", *EVENTS], 1, 1),
		)
		link = meta.get_field("hr_api_notification_log")
		self.assertEqual((link.fieldtype, link.options or "", link.read_only), ("Data", "", 1))


class TestLeaveEvents(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()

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
			for doctype, field in (
				("Comment", "reference_name"),
				("Version", "docname"),
				("Leave Ledger Entry", "transaction_name"),
				(PWA, "reference_document_name"),
				("DocShare", "share_name"),
			):
				frappe.db.delete(doctype, {field: name})
			frappe.db.delete("Leave Application", name)

	def _apply(self, start, end) -> str:
		frappe.set_user(EMPLOYEE_USER)
		return leave.apply(
			"Annual Leave",
			str(frappe.utils.add_days(self.monday, start)),
			str(frappe.utils.add_days(self.monday, end)),
			reason="Family visit",
		)["name"]

	def test_real_leave_events(self):
		approved = self._apply(0, 0)
		frappe.set_user("Administrator")
		self.assertEqual(_events("Leave Application", approved, MANAGER_USER), ["request_new"])
		frappe.set_user(MANAGER_USER)
		approvals.act("leave", approved, "approve")
		frappe.set_user("Administrator")
		self.assertEqual(_events("Leave Application", approved, EMPLOYEE_USER), ["request_approved"])

		rejected = self._apply(2, 2)
		frappe.set_user(MANAGER_USER)
		approvals.act("leave", rejected, "reject", reason="Busy week")
		frappe.set_user("Administrator")
		self.assertEqual(_events("Leave Application", rejected, MANAGER_USER), ["request_new"])
		self.assertEqual(_events("Leave Application", rejected, EMPLOYEE_USER), ["request_rejected"])


class TestShiftAttendanceEvents(attendance_shift_tests.ApprovalTestCase):
	def test_shift_events(self):
		approved = self._shift_request(0)
		frappe.set_user("Administrator")
		self.assertEqual(_events("Shift Request", approved, MANAGER_USER), ["request_new"])
		frappe.set_user(MANAGER_USER)
		approvals.act("shift", approved, "approve")
		frappe.set_user("Administrator")
		self.assertEqual(_events("Shift Request", approved, EMPLOYEE_USER), ["request_approved"])

		rejected = self._shift_request(1)
		frappe.set_user(MANAGER_USER)
		approvals.act("shift", rejected, "reject", reason="We are short on the day shift")
		frappe.set_user("Administrator")
		self.assertEqual(_events("Shift Request", rejected, EMPLOYEE_USER), ["request_rejected"])

	def test_shift_reroute_notifies_as_new(self):
		"""hr_api's re-routing tells the new approver with HRMS's notify_approver."""
		name = self._shift_request(0)
		frappe.set_user("Administrator")
		employee = frappe.get_doc("Employee", self.seed["employee"])
		employee.shift_request_approver = HR_USER
		employee.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Shift Request", name, "approver"), HR_USER)
		self.assertEqual(_events("Shift Request", name, HR_USER), ["request_new"])

	def test_attendance_decision_events(self):
		approved = self._attendance_request(0)
		frappe.set_user(HR_USER)
		approvals.act("attendance", approved, "approve")
		rejected = self._attendance_request(self._working_offset(1))
		frappe.set_user(HR_USER)
		approvals.act("attendance", rejected, "reject", reason="No client visit that day")
		frappe.set_user("Administrator")
		self.assertEqual(_events("Attendance Request", approved, EMPLOYEE_USER), ["request_approved"])
		self.assertEqual(_events("Attendance Request", rejected, EMPLOYEE_USER), ["request_rejected"])


class TestExpenseEvents(expense_tests.ExpenseApprovalTestCase):
	def test_expense_events(self):
		approved = self._claim()
		self.assertEqual(_events("Expense Claim", approved, MANAGER_USER), ["request_new"])
		frappe.set_user(MANAGER_USER)
		approvals.act("expense", approved, "approve")
		frappe.set_user("Administrator")
		self.assertEqual(_events("Expense Claim", approved, EMPLOYEE_USER), ["request_approved"])

		rejected = self._claim()
		frappe.set_user(MANAGER_USER)
		approvals.act("expense", rejected, "reject", reason="No receipt for lunch")
		frappe.set_user("Administrator")
		self.assertEqual(_events("Expense Claim", rejected, MANAGER_USER), ["request_new"])
		self.assertEqual(_events("Expense Claim", rejected, EMPLOYEE_USER), ["request_rejected"])


class TestAnnouncementsAndPermissions(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		_ensure_user(SUPPORT_USER, "Sara", ["System Manager"])

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.delete_doc("User", SUPPORT_USER, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self.logs = []
		self._clean()

	def tearDown(self):
		frappe.set_user("Administrator")
		self._clean()

	def _clean(self):
		logs = frappe.get_all(LOG, {"subject": ("like", f"%{MARKER}%")}, pluck="name") + self.logs
		frappe.db.delete(PWA, {"hr_api_notification_log": ("in", logs or [""])})
		frappe.db.delete(PWA, {"message": ("like", f"%{MARKER}%")})
		frappe.db.delete(LOG, {"name": ("in", logs or [""])})
		frappe.db.delete("Email Queue", {"message": ("like", f"%{MARKER}%")})
		frappe.db.delete("Error Log", {"reference_doctype": LOG, "reference_name": ("in", logs or [""])})

	def _log(self, for_user=EMPLOYEE_USER, type="Alert", subject=None, document_type="Leave Application", document_name=COMPANY):
		log = frappe.get_doc(
			{
				"doctype": LOG,
				"type": type,
				"for_user": for_user,
				"from_user": "Administrator",
				"subject": subject or f"<b>Office closed</b> Thursday ({MARKER})",
				"document_type": document_type,
				"document_name": document_name,
			}
		)
		log.insert(ignore_permissions=True)
		self.logs.append(log.name)
		return log

	def _row(self, to_user, read=0) -> str:
		"""A plain notification of `to_user`'s, inserted as HRMS does (ignore_permissions)."""
		return (
			frappe.get_doc(
				{
					"doctype": PWA,
					"from_user": "Administrator",
					"to_user": to_user,
					"message": f"Hello ({MARKER})",
					"read": read,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _mirrored(self, log) -> list[frappe._dict]:
		return frappe.get_all(
			PWA,
			{"hr_api_notification_log": log},
			[
				"to_user",
				"message",
				"hr_api_event",
				"reference_document_type",
				"reference_document_name",
				"read",
			],
		)

	# --- announcements (N1)

	def test_mirror_alert_for_employee(self):
		log = self._log(subject="<b>Office closed</b> Thursday")
		self.assertEqual(
			self._mirrored(log.name),
			[
				{
					"to_user": EMPLOYEE_USER,
					"message": "Office closed Thursday",
					"hr_api_event": "announcement",
					"reference_document_type": "Leave Application",
					"reference_document_name": COMPANY,
					"read": 0,
				}
			],
		)

	def test_crm_alert_not_mirrored(self):
		for dt in ("Lead", "ToDo", None):
			log = self._log(document_type=dt)
			self.assertEqual(self._mirrored(log.name), [], dt)

	def test_connect_doctype_alert_mirrored(self):
		log = self._log(document_type="HR Policy")
		self.assertEqual(len(self._mirrored(log.name)), 1)

	def test_mirror_collapses_whitespace_and_caps_length(self):
		log = self._log(subject=f"<p>Eid\n  holidays</p><p>Q&amp;A</p><br>{'x' * 600} {MARKER}")
		(row,) = self._mirrored(log.name)
		self.assertTrue(row.message.startswith("Eid holidays Q&A xxx"), row.message)
		self.assertEqual(len(row.message), events.MAX_ANNOUNCEMENT_LENGTH)

	def test_mirror_never_stores_markup(self):
		"""HRMS's PWA renders messages as HTML: escaped markup in a subject must not come back live."""
		for subject, kept in (
			("&lt;script&gt;alert(1)&lt;/script&gt; Payday", "Payday"),
			("&lt;img src=x onerror=alert(1)&gt; Payday", "Payday"),
			("<b>&lt;b&gt;</b>5 &gt; 3 &amp;&amp; 2 &lt; 4", "5 3 && 2 4"),
			("&amp;lt;img src=x onerror=alert(1)&amp;gt;", ""),
		):
			log = self._log(subject=f"{subject} {MARKER}")
			(row,) = self._mirrored(log.name)
			self.assertNotIn("<", row.message, subject)
			self.assertNotIn(">", row.message, subject)
			self.assertIn(kept, row.message, subject)
		self.assertEqual(events.plain_text("<b>Office closed</b> Thursday"), "Office closed Thursday")
		self.assertEqual(events.plain_text("<p>Q&amp;A</p>"), "Q&A")
		# Bidi controls are removed (an RLO could reverse the text around it), entities included.
		self.assertEqual(
			events.plain_text("\u202eSalim\u202c &#x2067;Al\u061c-\u200eHarthy\u2069 \u200f"),
			"Salim Al-Harthy",
		)

	def test_deleting_the_log_keeps_the_inbox_row_working(self):
		"""Final review M8: hr_api_notification_log is Data. Deleting the Notification Log from the
		desk succeeds, and the mirrored row (now pointing at nothing) still saves. A site that has
		the field as a Link is converted by the patch (Frappe refuses Link -> Data in Custom Field)."""
		from future.patches.mobile import notification_log_field_to_data

		field = {"dt": PWA, "fieldname": "hr_api_notification_log"}
		frappe.db.set_value("Custom Field", field, {"fieldtype": "Link", "options": LOG})
		frappe.clear_cache(doctype=PWA)
		self.assertEqual(frappe.get_meta(PWA).get_field("hr_api_notification_log").fieldtype, "Link")
		notification_log_field_to_data.execute()
		notification_log_field_to_data.execute()  # idempotent
		self.assertEqual(frappe.get_meta(PWA).get_field("hr_api_notification_log").fieldtype, "Data")
		self.assertFalse(frappe.get_meta(PWA).get_field("hr_api_notification_log").options)
		log = self._log()
		(name,) = frappe.get_all(PWA, {"hr_api_notification_log": log.name}, pluck="name")
		frappe.delete_doc(LOG, log.name, ignore_permissions=True)
		self.assertFalse(frappe.db.exists(LOG, log.name))
		doc = frappe.get_doc(PWA, name)
		self.assertEqual(doc.hr_api_notification_log, log.name)
		doc.read = 1
		doc.save(ignore_permissions=True)  # a Link to a deleted log would fail validation here
		self.assertEqual(frappe.db.get_value(PWA, name, "read"), 1)

	def test_mirror_skips(self):
		share = self._log(type="Share")
		admin = self._log(for_user="Administrator")
		support = self._log(for_user=SUPPORT_USER)  # a user without an Employee
		empty = self._log(subject=f"<img src='x.png'><!-- {MARKER} -->")
		for log in (share, admin, support):
			self.assertEqual(self._mirrored(log.name), [])
		self.assertEqual(self._mirrored(empty.name), [])

	def test_mirror_skips_inactive_employee(self):
		employee = self.seed["employee"]
		frappe.db.set_value("Employee", employee, "status", "Inactive")
		try:
			log = self._log()
		finally:
			frappe.db.set_value("Employee", employee, "status", "Active")
		self.assertEqual(self._mirrored(log.name), [])

	def test_mirror_failure_never_breaks_the_log(self):
		with patch.object(events, "_mirror", side_effect=frappe.ValidationError("boom")):
			log = self._log()
		self.assertTrue(frappe.db.exists(LOG, log.name))
		self.assertEqual(self._mirrored(log.name), [])
		self.assertTrue(frappe.db.exists("Error Log", {"reference_doctype": LOG, "reference_name": log.name}))

	def test_mirror_failure_undoes_its_writes(self):
		"""A failure after the PWA Notification was written rolls it back to the savepoint."""
		real = events._mirror

		def mirror_then_fail(doc):
			real(doc)
			raise frappe.ValidationError("after insert")

		with patch.object(events, "_mirror", side_effect=mirror_then_fail):
			log = self._log()
		self.assertTrue(frappe.db.exists(LOG, log.name))
		self.assertEqual(self._mirrored(log.name), [])

	def test_classify_keeps_a_preset_event(self):
		name = (
			frappe.get_doc(
				{
					"doctype": PWA,
					"to_user": EMPLOYEE_USER,
					"message": _decided_message("Leave Application", f"X ({MARKER})", "Approved"),
					"hr_api_event": "announcement",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		self.assertEqual(frappe.db.get_value(PWA, name, "hr_api_event"), "announcement")
		self.assertEqual(frappe.db.get_value(PWA, self._row(EMPLOYEE_USER), "hr_api_event"), "other")

	# --- own rows only (N4)

	def test_rest_list_only_own(self):
		mine = self._row(EMPLOYEE_USER)
		theirs = self._row(MANAGER_USER)
		frappe.set_user(EMPLOYEE_USER)
		listed = frappe.get_list(PWA, pluck="name", limit_page_length=0)
		self.assertIn(mine, listed)
		self.assertNotIn(theirs, listed)
		self.assertEqual(
			frappe.get_list(PWA, filters={"to_user": MANAGER_USER}, pluck="name", limit_page_length=0), []
		)
		self.assertEqual(frappe.db.count(PWA, {"to_user": MANAGER_USER, "name": theirs}), 1)  # db: no perms

	def test_get_others_forbidden(self):
		mine = self._row(EMPLOYEE_USER)
		theirs = self._row(MANAGER_USER)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(frappe.get_doc(PWA, mine).to_user, EMPLOYEE_USER)
		frappe.get_doc(PWA, mine).check_permission("read")
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc(PWA, theirs).check_permission("read")
		with self.assertRaises(frappe.PermissionError):
			frappe.client.get(PWA, theirs)
		self.assertFalse(frappe.has_permission(PWA, "read", theirs))
		self.assertTrue(frappe.has_permission(PWA, "read", mine))

	def test_system_manager_sees_all(self):
		mine = self._row(EMPLOYEE_USER)
		theirs = self._row(MANAGER_USER)
		for user in ("Administrator", SUPPORT_USER):
			frappe.set_user(user)
			listed = frappe.get_list(PWA, pluck="name", limit_page_length=0)
			self.assertTrue({mine, theirs} <= set(listed), user)
			self.assertEqual(frappe.client.get(PWA, theirs)["to_user"], MANAGER_USER)

	def test_hrms_paths_keep_working(self):
		"""HRMS's unread count and mark-all-read (and bootstrap's count) for the user's own rows;
		another user's rows are untouched."""
		mine = [self._row(EMPLOYEE_USER), self._row(EMPLOYEE_USER)]
		theirs = self._row(MANAGER_USER)
		frappe.set_user(EMPLOYEE_USER)
		unread = get_unread_notifications_count()
		self.assertGreaterEqual(unread, 2)
		self.assertEqual(bootstrap.get()["unread_notifications"], unread)
		mark_all_notifications_as_read()
		self.assertEqual(get_unread_notifications_count(), 0)
		self.assertEqual(bootstrap.get()["unread_notifications"], 0)
		frappe.set_user("Administrator")
		self.assertEqual({frappe.db.get_value(PWA, n, "read") for n in mine}, {1})
		self.assertEqual(frappe.db.get_value(PWA, theirs, "read"), 0)
		frappe.set_user(MANAGER_USER)
		self.assertGreaterEqual(get_unread_notifications_count(), 1)

	def test_inserts_as_another_user_keep_working(self):
		"""HRMS's mixin and hr_api insert a row for someone else while the session is the sender's
		(ignore_permissions); the own-rows rule does not stop them."""
		frappe.set_user(MANAGER_USER)
		name = self._row(EMPLOYEE_USER)
		self.assertEqual(
			frappe.db.get_value(PWA, name, ["to_user", "hr_api_event"]), (EMPLOYEE_USER, "other")
		)


class TestClassifyPatch(IntegrationTestCase):
	"""future.patches.mobile.classify_pwa_notifications: backfills rows inserted before classification."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.names = []

	def tearDown(self):
		frappe.db.delete(PWA, {"name": ("in", self.names or [""])})

	def _row(self, message, event=None) -> str:
		name = (
			frappe.get_doc({"doctype": PWA, "to_user": EMPLOYEE_USER, "message": message})
			.insert(ignore_permissions=True)
			.name
		)
		# As a row from before hr_api classified at insert (NULL), or one already classified.
		frappe.db.set_value(PWA, name, "hr_api_event", event, update_modified=False)
		self.names.append(name)
		return name

	def test_backfills_unclassified_rows_only(self):
		new = self._row(_new_message("Fatma Al-Balushi", "Leave Application", "X-1"))
		approved = self._row(_decided_message("Expense Claim", "X-2", "Approved"))
		rejected = self._row(_decided_message("Shift Request", "X-3", "Rejected"))
		other = self._row("Hello")
		empty = self._row(_decided_message("Leave Application", "X-4", "Approved"), "")
		kept = self._row(_decided_message("Leave Application", "X-5", "Approved"), "announcement")
		modified = frappe.db.get_value(PWA, new, "modified")
		with patch.object(patch_module, "BATCH_SIZE", 2):  # several batches
			patch_module.execute()
		self.assertEqual(
			[
				frappe.db.get_value(PWA, n, "hr_api_event")
				for n in (new, approved, rejected, other, empty, kept)
			],
			[
				"request_new",
				"request_approved",
				"request_rejected",
				"other",
				"request_approved",
				"announcement",
			],
		)
		self.assertEqual(frappe.db.get_value(PWA, new, "modified"), modified)
		self.assertFalse(frappe.db.exists(PWA, {"hr_api_event": ("is", "not set")}))
		patch_module.execute()  # idempotent
		self.assertEqual(frappe.db.get_value(PWA, kept, "hr_api_event"), "announcement")

	def test_backfill_uses_keyset_pagination(self):
		"""Final review M7: each batch starts after the previous batch's last name (no rescans
		from the start of the table), and the loop ends on a short batch."""
		names = [self._row(_decided_message("Leave Application", f"K-{i}", "Approved")) for i in range(5)]
		calls = []
		real = frappe.get_all

		def spy(doctype, *args, **kwargs):
			result = real(doctype, *args, **kwargs)
			if doctype == PWA:
				calls.append((dict(kwargs["filters"]), [r.name for r in result]))
			return result

		with patch.object(patch_module, "BATCH_SIZE", 2), patch.object(patch_module.frappe, "get_all", spy):
			patch_module.execute()
		self.assertNotIn("name", calls[0][0])
		for (_filters, previous), (filters, batch) in itertools.pairwise(calls):
			self.assertEqual(filters["name"], (">", previous[-1]))
			self.assertTrue(all(n > previous[-1] for n in batch))
		self.assertLess(len(calls[-1][1]), 2)  # stopped on a short (or empty) batch
		self.assertEqual({frappe.db.get_value(PWA, n, "hr_api_event") for n in names}, {"request_approved"})
		self.assertTrue(frappe.db.exists("Custom Field", {"dt": PWA, "fieldname": "hr_api_event"}))
