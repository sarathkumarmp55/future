"""What each PWA Notification is about (Plan 5 N2), and announcements copied into it (N1).

HRMS's PWANotificationsMixin writes request events as English HTML in two shapes (hr_api's own
attendance decision and re-routing notices use the same ones):
- notify_approver: "<strong>{employee}</strong> raised a new <strong>{doctype}</strong> for approval: {name}"
- notify_approval_status: "... has been <strong>{Approved|Rejected}</strong> by <strong>{user}</strong>"
`hr_api_event` records which, once, as the row is inserted; the app and the push sender read it
instead of parsing messages. Tests pin the patterns against rows made by real HRMS saves, so a
change of HRMS's wording fails CI rather than silently turning events into "other"."""

import html
import re

import frappe
from frappe.utils import strip_html

EVENTS = ("request_new", "request_approved", "request_rejected", "announcement", "other")
NEW_RE = re.compile(r"raised a new <strong>[^<]+</strong> for approval")
DECIDED_RE = re.compile(r"has been <strong>(Approved|Rejected)</strong>")
DECIDED_EVENTS = {"Approved": "request_approved", "Rejected": "request_rejected"}
# The longest announcement text kept (a push body is far shorter; the subject is free text).
MAX_ANNOUNCEMENT_LENGTH = 500
MIRROR_SAVEPOINT = "hr_api_mirror_alert"
# Tags that end a line or block: a space in the plain text, so words do not run together.
BREAK_TAG_RE = re.compile(r"<(?:br|hr|/p|/div|/li|/h[1-6]|/tr|/td|/th)\b[^>]*>", re.IGNORECASE)
# Bidi controls: ALM, LRM, RLM, the embeddings and overrides (LRE..RLO) and the isolates (LRI..PDI).
# A value carrying one (a user's name with an RLO) could reverse or leak direction into the
# sentence around it; render.isolate adds its own balanced pair instead.
BIDI_CONTROLS_RE = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def classify_message(message: str) -> str:
	"""The event a PWA Notification message describes: one of EVENTS, never "announcement"."""
	message = message or ""
	if NEW_RE.search(message):
		return "request_new"
	decided = DECIDED_RE.search(message)
	if decided:
		return DECIDED_EVENTS[decided.group(1)]
	return "other"


def classify(doc, method=None) -> None:
	"""doc_events hook (PWA Notification, before_insert). A row inserted with an event already
	set (an announcement, see mirror_alert) keeps it."""
	if doc.get("hr_api_event") in EVENTS:
		return
	doc.hr_api_event = classify_message(doc.get("message"))


def plain_text(value: str | None) -> str:
	"""An HTML subject as one line of text with no markup: tags dropped (a line or block break
	becomes a space), entities decoded, bidi controls removed, whitespace collapsed. HRMS's PWA renders a message as HTML
	(v-html), so entities that decode to markup (`&lt;img onerror=...&gt;`) are stripped as tags
	too, and any angle bracket left over is removed."""
	text = html.unescape(_strip_tags(value or ""))
	text = _strip_tags(text).replace("<", "").replace(">", "")
	return " ".join(BIDI_CONTROLS_RE.sub("", text).split())


def _strip_tags(text: str) -> str:
	return strip_html(BREAK_TAG_RE.sub(" ", text))


HR_MODULES = ("HR", "Payroll")
CONNECT_DOCTYPES = ("HR Policy", "Social Post", "Institution Update", "Connect Course")


def _is_hr_document(document_type) -> bool:
	"""True for HR documents (hrms modules HR / Payroll) and the Future Connect doctypes; CRM and
	other alerts (Lead, Opportunity, ToDo, Lead Handover, ...) are not HR announcements."""
	if not document_type:
		return False
	if document_type in CONNECT_DOCTYPES:
		return True
	try:
		return frappe.get_meta(document_type).module in HR_MODULES
	except Exception:
		return False


def mirror_alert(doc, method=None) -> None:
	"""doc_events hook (Notification Log, after_insert): an Alert (a Notification doctype's system
	notification: HR's announcements) for a user with an Active Employee also goes to their app
	inbox, as plain text. Runs inside the job that inserts the Notification Log, which it never
	fails: an error is logged and its writes are undone."""
	if doc.get("type") != "Alert" or not doc.get("for_user"):
		return
	if not _is_hr_document(doc.get("document_type")):
		return
	frappe.db.savepoint(MIRROR_SAVEPOINT)
	try:
		_mirror(doc)
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		raise  # MariaDB has rolled back (or still holds) more than the savepoint: the job retries
	except Exception:
		frappe.db.rollback(save_point=MIRROR_SAVEPOINT)
		frappe.log_error(
			title="hr_api: announcement not mirrored",
			reference_doctype=doc.doctype,
			reference_name=doc.name,
		)


def _mirror(doc) -> None:
	if not frappe.db.exists("Employee", {"user_id": doc.for_user, "status": "Active"}):
		return
	message = plain_text(doc.get("subject"))[:MAX_ANNOUNCEMENT_LENGTH]
	if not message:
		return
	frappe.get_doc(
		{
			"doctype": "PWA Notification",
			"from_user": doc.get("from_user"),
			"to_user": doc.for_user,
			"message": message,
			"reference_document_type": doc.get("document_type"),
			"reference_document_name": doc.get("document_name"),
			"hr_api_event": "announcement",
			"hr_api_notification_log": doc.name,
		}
	).insert(ignore_permissions=True)
