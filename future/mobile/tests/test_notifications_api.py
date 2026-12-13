"""Plan 5 Task 2: the inbox API (list, read, read_all) and its rendering (N3, R6).

fatma applies for leave; salim (her approver) approves it; HR sends one announcement (a
Notification Log Alert, mirrored into fatma's inbox)."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.api.v1 import approvals, bootstrap, leave, notifications
from future.mobile.notifications import render
from future.mobile.notifications.events import BIDI_CONTROLS_RE, EVENTS
from future.mobile.tests.seed import COMPANY, EMPLOYEE_USER, MANAGER_USER, run
from future.mobile.tests.test_leave import _free_week

PWA = "PWA Notification"
LOG = "Notification Log"
MARKER = "hr_api notifications api test"
KEYS = {"name", "event", "kind", "doc", "title", "body", "read", "created"}
COPY_EN = {
	"New leave request",
	"New expense claim",
	"New shift request",
	"New attendance request",
	"Leave request approved",
	"Leave request rejected",
	"Expense claim approved",
	"Expense claim rejected",
	"Shift request approved",
	"Shift request rejected",
	"Attendance request approved",
	"Attendance request rejected",
	"New announcement",
	"Notification",
	"Tap to see the details.",
	"Open Future Connect to read it.",
	"You have a new notification.",
}
COPY_AR = {
	"طلب إجازة جديد",
	"مطالبة مصروفات جديدة",
	"طلب وردية جديد",
	"طلب حضور جديد",
	"تمت الموافقة على طلب الإجازة",
	"تم رفض طلب الإجازة",
	"تمت الموافقة على مطالبة المصروفات",
	"تم رفض مطالبة المصروفات",
	"تمت الموافقة على طلب الوردية",
	"تم رفض طلب الوردية",
	"تمت الموافقة على طلب الحضور",
	"تم رفض طلب الحضور",
	"إعلان جديد",
	"إشعار",
	"اضغط لعرض التفاصيل.",
	"افتح Future Connect لقراءته.",
	"لديك إشعار جديد.",
}
FSI, PDI = "\u2068", "\u2069"


def _iso(value: str) -> str:
	return f"{FSI}{value}{PDI}"


DOCTYPES = {
	"leave": "Leave Application",
	"expense": "Expense Claim",
	"shift": "Shift Request",
	"attendance": "Attendance Request",
	"advance": "Employee Advance",
}


class TestNotificationsApi(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)

	def setUp(self):
		frappe.set_user("Administrator")
		self.lang = frappe.local.lang
		self._clean()
		frappe.set_user(EMPLOYEE_USER)
		self.leave = leave.apply(
			"Annual Leave", str(self.monday), str(self.monday), reason=f"Family visit ({MARKER})"
		)["name"]
		frappe.set_user(MANAGER_USER)
		approvals.act("leave", self.leave, "approve")
		frappe.set_user("Administrator")
		self.log = frappe.get_doc(
			{
				"doctype": LOG,
				"type": "Alert",
				"for_user": EMPLOYEE_USER,
				"from_user": "Administrator",
				"subject": f"<b>Office closed</b> Thursday ({MARKER})",
				"email_content": "<p>The office is closed on <b>Thursday</b>.</p><p>Q&amp;A at 9</p>",
				"document_type": "Leave Type",
				"document_name": COMPANY,
			}
		).insert(ignore_permissions=True)
		self.announcement = frappe.db.get_value(PWA, {"hr_api_notification_log": self.log.name})
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.local.lang = self.lang
		frappe.set_user("Administrator")
		self._clean()

	def _clean(self):
		names = frappe.get_all("Leave Application", {"employee": self.seed["employee"]}, pluck="name")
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
		# fatma's inbox holds this test's rows only.
		frappe.db.delete(PWA, {"to_user": EMPLOYEE_USER})
		frappe.db.delete(PWA, {"message": ("like", f"%{MARKER}%")})
		frappe.db.delete(LOG, {"subject": ("like", f"%{MARKER}%")})
		frappe.db.delete("Email Queue", {"message": ("like", f"%{MARKER}%")})

	def _row(self, to_user, message=f"Hello ({MARKER})", **fields) -> str:
		doc = frappe.get_doc(
			{"doctype": PWA, "from_user": MANAGER_USER, "to_user": to_user, "message": message, **fields}
		)
		return str(doc.insert(ignore_permissions=True).name)

	def test_list_shape_and_order(self):
		result = notifications.list()
		self.assertEqual(set(result), {"items", "unread", "has_more"})
		self.assertEqual(result["unread"], 2)
		self.assertFalse(result["has_more"])
		announcement, decided = result["items"]
		for item in result["items"]:
			self.assertEqual(set(item), KEYS)
			self.assertRegex(item["created"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
			self.assertNotIn("<", item["title"] + item["body"])
		self.assertEqual(
			decided,
			{
				**decided,
				"event": "request_approved",
				"kind": "leave",
				"doc": self.leave,
				"title": "Leave request approved",
				"body": f"{_iso(self.leave)} · by {_iso('Salim Al-Harthy')}",
				"read": False,
			},
		)
		self.assertEqual(
			announcement,
			{
				**announcement,
				"name": str(self.announcement),
				"event": "announcement",
				"kind": None,
				"doc": COMPANY,
				"title": _iso(f"Office closed Thursday ({MARKER})"),
				"body": _iso("The office is closed on Thursday. Q&A at 9"),
				"read": False,
			},
		)
		self.assertGreaterEqual(announcement["created"], decided["created"])

		first = notifications.list(page_length=1)
		self.assertEqual([i["name"] for i in first["items"]], [announcement["name"]])
		self.assertTrue(first["has_more"])
		second = notifications.list(start=1, page_length=1)
		self.assertEqual([i["name"] for i in second["items"]], [decided["name"]])
		self.assertFalse(second["has_more"])

	def test_list_is_own_rows_only(self):
		"""salim's request_new is in his inbox, not fatma's; Administrator sees only his own too."""
		frappe.set_user(MANAGER_USER)
		mine = notifications.list(page_length=50)["items"]
		new = next(i for i in mine if i["doc"] == self.leave)
		self.assertEqual(
			(new["event"], new["kind"], new["title"], new["body"]),
			(
				"request_new",
				"leave",
				"New leave request",
				f"From {_iso('Fatma Al-Balushi')} · {_iso(self.leave)}",
			),
		)
		frappe.set_user("Administrator")
		listed = {i["name"] for i in notifications.list(page_length=50)["items"]}
		self.assertNotIn(new["name"], listed)
		self.assertNotIn(str(self.announcement), listed)

	def test_list_follows_request_language(self):
		frappe.local.lang = "ar"
		decided = notifications.list()["items"][1]
		self.assertEqual(decided["title"], "تمت الموافقة على طلب الإجازة")
		# Exact code points: each Latin value in its own FSI...PDI, the Arabic words outside them.
		self.assertEqual(
			decided["body"],
			"\u2068" + self.leave + "\u2069 · \u0628\u0648\u0627\u0633\u0637\u0629 "
			"\u2068Salim Al-Harthy\u2069",
		)
		frappe.local.lang = "en"
		self.assertEqual(notifications.list()["items"][1]["title"], "Leave request approved")

	def test_unclassified_and_unsupported_rows(self):
		"""A row the backfill has not reached is classified on the fly; a request event about a
		kind without copy, or a plain message, renders as "other", markup removed."""
		decided = self._row(
			EMPLOYEE_USER,
			f"<strong>Your</strong> <strong>Shift Request</strong> HR-SHR-1 has been "
			f"<strong>Rejected</strong> by <strong>Salim Al-Harthy</strong> ({MARKER})",
			reference_document_type="Shift Request",
			reference_document_name="HR-SHR-1",
		)
		frappe.db.set_value(PWA, decided, "hr_api_event", None, update_modified=False)
		advance = self._row(
			EMPLOYEE_USER,
			f"<strong>Your</strong> <strong>Employee Advance</strong> X has been "
			f"<strong>Approved</strong> by <strong>Salim</strong> ({MARKER})",
			reference_document_type="Employee Advance",
			reference_document_name="HR-EAD-1",
		)
		plain = self._row(EMPLOYEE_USER, f"<p>Hello &lt;img src=x onerror=alert(1)&gt;</p> ({MARKER})")
		items = {i["name"]: i for i in notifications.list(page_length=50)["items"]}
		self.assertEqual(
			(items[decided]["event"], items[decided]["kind"], items[decided]["title"]),
			("request_rejected", "shift", "Shift request rejected"),
		)
		self.assertEqual(items[decided]["body"], f"{_iso('HR-SHR-1')} · by {_iso('Salim Al-Harthy')}")
		self.assertEqual(
			(items[advance]["event"], items[advance]["kind"], items[advance]["title"]),
			("other", "advance", "Notification"),
		)
		self.assertEqual(
			items[advance]["body"], _iso(f"Your Employee Advance X has been Approved by Salim ({MARKER})")
		)
		self.assertEqual((items[plain]["event"], items[plain]["body"]), ("other", _iso(f"Hello ({MARKER})")))

	def test_arabic_body_bidi(self):
		"""Plan 5 final review I1: in Arabic the sentence resolves RTL (its first strong character
		outside the isolates is Arabic), each Latin value is one isolate, no other bidi control
		appears, and a value's own bidi controls (an RLO in a name) are removed."""
		spoof = "Salim\u202e Al-Harthy\u200f\u2066"
		row = {
			"hr_api_event": "request_approved",
			"reference_document_type": "Leave Application",
			"reference_document_name": "HR-LAP-2026-00012\u202d",
			"from_user": MANAGER_USER,
		}
		body = render.in_app(row, "ar", {MANAGER_USER: spoof})["body"]
		self.assertEqual(
			body,
			"\u2068HR-LAP-2026-00012\u2069 · \u0628\u0648\u0627\u0633\u0637\u0629 \u2068Salim Al-Harthy\u2069",
		)
		outside = body
		for value in ("HR-LAP-2026-00012", "Salim Al-Harthy"):
			outside = outside.replace(_iso(value), "")
		self.assertIsNone(BIDI_CONTROLS_RE.search(outside))
		self.assertEqual(body.count(FSI), 2)
		self.assertEqual(body.count(PDI), 2)
		first_strong = next(c for c in outside if c.isalpha())
		self.assertTrue("\u0600" <= first_strong <= "\u06ff", first_strong)
		new = render.in_app({**row, "hr_api_event": "request_new"}, "ar", {MANAGER_USER: spoof})["body"]
		self.assertEqual(new, "\u0645\u0646 \u2068Salim Al-Harthy\u2069 · \u2068HR-LAP-2026-00012\u2069")
		# No actor: the document alone, still one isolate (a lone Latin name resolves LTR).
		self.assertEqual(render.in_app(row, "ar", {})["body"], _iso("HR-LAP-2026-00012"))
		# Announcements and other rows: the whole admin or HRMS text is one isolate, cleaned.
		announcement = render.in_app(
			{"hr_api_event": "announcement", "message": "\u202eOffice closed", "email_content": ""},
			"ar",
			{},
		)
		self.assertEqual(announcement, {"title": _iso("Office closed"), "body": ""})
		self.assertEqual(
			render.in_app({"hr_api_event": "other", "message": "Hi\u200e"}, "ar", {})["body"], _iso("Hi")
		)

	def test_lock_screen_has_no_details(self):
		rows = [
			{
				"hr_api_event": event,
				"reference_document_type": doctype,
				"reference_document_name": "HR-LAP-2026-00042",
				"from_user": MANAGER_USER,
				"message": "<strong>Fatma Al-Balushi</strong> raised a new <strong>Leave Application</strong>"
				" for approval: HR-LAP-2026-00042 by <strong>Salim Al-Harthy</strong>",
			}
			for event in (*EVENTS, None)
			for doctype in (*DOCTYPES.values(), "Company", None)
		]
		real = frappe.get_all(PWA, fields=notifications.FIELDS)
		self.assertTrue(real)
		for lang, copy in (("en", COPY_EN), ("ar", COPY_AR)):
			for row in [*rows, *real]:
				text = render.lock_screen(row, lang)
				self.assertEqual(set(text), {"title", "body"})
				for value in text.values():
					self.assertIn(value, copy, (lang, row))
					for detail in ("HR-LAP", self.leave, "Salim", "Fatma", "Office"):
						self.assertNotIn(detail, value)
		self.assertEqual(
			render.lock_screen(
				{"hr_api_event": "request_approved", "reference_document_type": DOCTYPES["leave"]}, "ar"
			),
			{"title": "تمت الموافقة على طلب الإجازة", "body": "اضغط لعرض التفاصيل."},
		)
		self.assertEqual(
			render.lock_screen({"hr_api_event": "announcement"}, "en"),
			{"title": "New announcement", "body": "Open Future Connect to read it."},
		)

	def test_read_own(self):
		decided = notifications.list()["items"][1]["name"]
		before = bootstrap.get()["unread_notifications"]
		self.assertEqual(notifications.read(decided), {"name": decided, "read": True})
		self.assertEqual(frappe.db.get_value(PWA, decided, "read"), 1)
		self.assertEqual(bootstrap.get()["unread_notifications"], before - 1)
		self.assertEqual(notifications.read(decided), {"name": decided, "read": True})  # idempotent
		self.assertEqual(frappe.db.get_value(LOG, self.log.name, "read"), 0)
		notifications.read(str(self.announcement))
		self.assertEqual(frappe.db.get_value(LOG, self.log.name, "read"), 1)
		self.assertEqual(notifications.list()["unread"], 0)

	def test_read_others_and_missing_same_error(self):
		frappe.set_user("Administrator")
		theirs = frappe.db.get_value(PWA, {"to_user": MANAGER_USER, "reference_document_name": self.leave})
		frappe.set_user(EMPLOYEE_USER)
		last = frappe.db.sql(f"select max(name) from `tab{PWA}`")[0][0]
		for name in (str(theirs), str(last + 1000), f"{self.announcement}abc", "", "x"):
			with self.assertRaises(frappe.PermissionError) as raised:
				notifications.read(name)
			self.assertEqual(str(raised.exception), "Notification not found.", name)
		self.assertEqual(frappe.db.get_value(PWA, theirs, "read"), 0)
		self.assertEqual(frappe.db.get_value(PWA, self.announcement, "read"), 0)

	def test_read_all(self):
		theirs = frappe.db.get_value(PWA, {"to_user": MANAGER_USER, "reference_document_name": self.leave})
		frappe.set_user("Administrator")
		their_log = frappe.get_doc(
			{
				"doctype": LOG,
				"type": "Alert",
				"for_user": MANAGER_USER,
				"from_user": "Administrator",
				"subject": f"Managers meeting ({MARKER})",
				"document_type": "Leave Type",
				"document_name": COMPANY,
			}
		).insert(ignore_permissions=True)
		their_mirror = frappe.db.get_value(PWA, {"hr_api_notification_log": their_log.name})
		self.assertTrue(their_mirror)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(notifications.read_all(), {"unread": 0})
		# Another user's mirrored announcement (log and inbox row) stays unread.
		self.assertEqual(frappe.db.get_value(LOG, their_log.name, "read"), 0)
		self.assertEqual(frappe.db.get_value(PWA, their_mirror, "read"), 0)
		listed = notifications.list()
		self.assertEqual(listed["unread"], 0)
		self.assertTrue(all(i["read"] for i in listed["items"]))
		self.assertEqual(frappe.db.get_value(LOG, self.log.name, "read"), 1)
		self.assertEqual(frappe.db.get_value(PWA, theirs, "read"), 0)

	def test_announcement_content_bounded_before_rendering(self):
		frappe.db.set_value(LOG, self.log.name, "email_content", "<p>" + "x" * 50000 + "</p>")
		seen = []
		real = render.plain_text

		def spy(value):
			seen.append(value)
			return real(value)

		with patch.object(render, "plain_text", spy):
			notifications.list()
		self.assertTrue(seen)
		self.assertLessEqual(max(len(v or "") for v in seen), notifications.MAX_EMAIL_CONTENT)

	def test_page_length_clamped(self):
		frappe.set_user("Administrator")
		for _i in range(55):
			self._row(EMPLOYEE_USER)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(len(notifications.list(page_length=500)["items"]), 50)
		self.assertTrue(notifications.list(page_length=500)["has_more"])
		self.assertEqual(len(notifications.list(page_length=0)["items"]), 1)
		self.assertEqual(len(notifications.list(page_length=-3)["items"]), 1)
		self.assertEqual(len(notifications.list(start=-5, page_length=2)["items"]), 2)
		far = notifications.list(start=10**40)
		self.assertEqual((far["items"], far["has_more"]), ([], False))
		self.assertEqual(len(notifications.list(start="50", page_length="10")["items"]), 7)
		for bad in ({"page_length": "abc"}, {"start": "1.5"}, {"page_length": None}):
			with self.assertRaises((frappe.ValidationError, frappe.FrappeTypeError)):
				notifications.list(**bad)
