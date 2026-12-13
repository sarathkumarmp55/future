"""The session user's notification inbox (Plan 5): HRMS's PWA Notification rows, newest first,
rendered in the request's language (render.in_app), and marking them read.

Always the session user's own rows, Administrator and System Manager included: the inbox is
personal (desk support reads others' over REST, see notifications.permissions)."""

import builtins

import frappe
from frappe import _
from hrms.api import get_unread_notifications_count, mark_all_notifications_as_read

from future.mobile.notifications import render

PWA = "PWA Notification"
LOG = "Notification Log"
DEFAULT_PAGE_LENGTH = 20
MAX_PAGE_LENGTH = 50
MAX_EMAIL_CONTENT = 20000  # raw HTML characters read for an announcement's body
MAX_START = 2**31  # far past any inbox; keeps LIMIT's offset a number MariaDB accepts
FIELDS = [
	"name",
	"from_user",
	"message",
	"read",
	"reference_document_type",
	"reference_document_name",
	"hr_api_event",
	"hr_api_notification_log",
	"creation",
]


@frappe.whitelist(methods=["GET"])
def inbox(start: int = 0, page_length: int = DEFAULT_PAGE_LENGTH) -> dict:
	"""{"items": [{name, event, kind, doc, title, body, read, created}], "unread", "has_more"}.
	`page_length` is clamped to 1..50 and `start` to ≥ 0."""
	# A non-integer never gets here: frappe checks the annotated types (FrappeTypeError, 417).
	start = min(max(int(start), 0), MAX_START)
	page_length = min(max(int(page_length), 1), MAX_PAGE_LENGTH)
	user = frappe.session.user
	rows = frappe.get_all(
		PWA,
		filters={"to_user": user},
		fields=FIELDS,
		order_by="creation desc, name desc",
		limit_start=start,
		limit_page_length=page_length + 1,
	)
	has_more = len(rows) > page_length
	rows = rows[:page_length]
	actors = _actors(rows)
	_attach_announcement_bodies(rows, user)
	lang = frappe.local.lang
	items = []
	for row in rows:
		event, kind = render.event_and_kind(row)
		items.append(
			{
				"name": str(row.name),
				"event": event,
				"kind": kind,
				"doc": row.reference_document_name or None,
				**render.in_app(row, lang, actors),
				"read": bool(row.read),
				"created": row.creation.strftime("%Y-%m-%d %H:%M:%S"),
			}
		)
	return {"items": items, "unread": get_unread_notifications_count(), "has_more": has_more}


@frappe.whitelist(methods=["POST"])
def read(name: str) -> dict:
	"""Mark one of the session user's notifications read, and its mirrored Notification Log:
	{"name", "read": True}. Another user's or a missing name: the same PermissionError."""
	user = frappe.session.user
	row = frappe.db.get_value(
		PWA, {"name": name, "to_user": user}, ["name", "read", "hr_api_notification_log"], as_dict=True
	)
	# The name column is an integer (autoincrement): MariaDB would match "12abc" to row 12.
	if not row or str(row.name) != str(name):
		frappe.throw(_("Notification not found."), frappe.PermissionError)
	if not row.read:
		frappe.db.set_value(PWA, row.name, "read", 1, update_modified=False)
	if row.hr_api_notification_log:
		frappe.db.set_value(
			LOG,
			{"name": row.hr_api_notification_log, "for_user": user, "read": 0},
			"read",
			1,
			update_modified=False,
		)
	return {"name": str(row.name), "read": True}


@frappe.whitelist(methods=["POST"])
def read_all() -> dict:
	"""Mark all the session user's notifications read (HRMS's own mark-all), and the Notification
	Logs mirrored into them: {"unread": 0}."""
	user = frappe.session.user
	mark_all_notifications_as_read()
	pwa, log = frappe.qb.DocType(PWA), frappe.qb.DocType(LOG)
	mirrored = (
		frappe.qb.from_(pwa)
		.select(pwa.hr_api_notification_log)
		.where((pwa.to_user == user) & pwa.hr_api_notification_log.isnotnull())
	)
	(
		frappe.qb.update(log)
		.set(log.read, 1)
		.where((log.for_user == user) & (log.read == 0) & log.name.isin(mirrored))
		.run()
	)
	return {"unread": 0}


def _actors(rows) -> dict[str, str]:
	users = {row.from_user for row in rows if row.from_user}
	if not users:
		return {}
	return dict(
		frappe.get_all("User", {"name": ("in", builtins.list(users))}, ["name", "full_name"], as_list=True)
	)


def _attach_announcement_bodies(rows, user: str) -> None:
	"""row.email_content: the mirrored Notification Log's, for announcements (render.in_app)."""
	logs = {row.hr_api_notification_log for row in rows if row.hr_api_notification_log}
	contents = (
		dict(
			frappe.get_all(
				LOG,
				{"name": ("in", builtins.list(logs)), "for_user": user},
				["name", "email_content"],
				as_list=True,
			)
		)
		if logs
		else {}
	)
	for row in rows:
		# Bounded before render.plain_text: an announcement's email_content is unlimited HTML.
		row.email_content = (contents.get(row.hr_api_notification_log) or "")[:MAX_EMAIL_CONTENT] or None


# Published as `future.mobile.api.v1.notifications.list` (the method name the app calls). This rebinds the
# module-global `list`, so code in this module must use `builtins.list` for the type and constructor;
# annotations are evaluated lazily (PEP 649) against module globals, so they need it too.
list = inbox
