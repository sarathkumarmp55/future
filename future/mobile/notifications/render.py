"""The words of a notification (Plan 5 N3, R6). HRMS writes PWA Notification messages as English
HTML outside `_()`, so hr_api re-renders them from one copy table, in any language:
- in_app: the inbox row in the request's language, with the actor and the document name;
- lock_screen: the push in the recipient's language, fixed copy only: no names, no document.

Never markup: every value that came from HRMS, a user or an admin goes through plain_text.

Bidi: in_app wraps each such value in its own FSI...PDI (isolate), so a Latin document name or
person's name sits inside an Arabic sentence as one unit and the sentence keeps its own direction
(UAX #9: a paragraph's or outer isolate's direction comes from the first strong character outside
nested isolates). plain_text has already removed any bidi control the value carried."""

import frappe
from frappe import _

from future.mobile.kinds import kind_for_doctype, offered
from future.mobile.notifications.events import EVENTS, classify_message, plain_text

REQUEST_EVENTS = ("request_new", "request_approved", "request_rejected")
# The request kinds with their own copy; a request event about any other doctype reads as "other".
COPY_KINDS = ("leave", "expense", "shift", "attendance")
MAX_ANNOUNCEMENT_BODY = 2000
FSI, PDI = "\u2068", "\u2069"  # FIRST STRONG ISOLATE, POP DIRECTIONAL ISOLATE


def isolate(value: str) -> str:
	"""A plain_text value as its own bidi isolate (FSI...PDI); "" stays "" (nothing to show)."""
	return f"{FSI}{value}{PDI}" if value else ""


def event_and_kind(row: dict) -> tuple[str, str | None]:
	"""(event, kind key) of a PWA Notification row as the app should treat it: a row not yet
	classified (hr_api_event NULL) is classified from its message, and a request event about a
	kind without copy (or no kind) is "other". The kind is kind_for_doctype's key, or None."""
	kind = kind_for_doctype(row.get("reference_document_type"))
	# a newer kind (Kind.opt_in) only for a build that asked for it: released builds see None, as before
	key = kind.key if kind and offered(kind) else None
	event = row.get("hr_api_event")
	if event not in EVENTS:
		event = classify_message(row.get("message"))
	if event in REQUEST_EVENTS and key not in COPY_KINDS:
		event = "other"
	return event, key


def in_app(row: dict, lang: str, actors: dict[str, str]) -> dict:
	"""{"title", "body"} of an inbox row in `lang`. `actors` maps from_user to a full name; an
	announcement's body is its Notification Log's `email_content` (in `row`, when mirrored)."""
	event, kind = event_and_kind(row)
	if event in REQUEST_EVENTS:
		doc = isolate(plain_text(row.get("reference_document_name")))
		actor = isolate(plain_text(actors.get(row.get("from_user")) or ""))
		if not actor:
			body = doc
		elif event == "request_new":
			body = _("From {0} · {1}", lang=lang).format(actor, doc)
		else:
			body = _("{0} · by {1}", lang=lang).format(doc, actor)
		return {"title": _title(event, kind, lang, row), "body": body}
	if event == "announcement":
		return {
			"title": isolate(plain_text(row.get("message"))),
			"body": isolate(plain_text(row.get("email_content"))[:MAX_ANNOUNCEMENT_BODY]),
		}
	return {"title": _("Notification", lang=lang), "body": isolate(plain_text(row.get("message")))}


def lock_screen(row: dict, lang: str) -> dict:
	"""{"title", "body"} of a push in `lang`: the copy table only (R6), whatever the row says."""
	event, kind = event_and_kind(row)
	if event in REQUEST_EVENTS:
		return {"title": _title(event, kind, lang, row), "body": _("Tap to see the details.", lang=lang)}
	if event == "announcement":
		return {
			"title": _("New announcement", lang=lang),
			"body": _("Open Future Connect to read it.", lang=lang),
		}
	return {"title": _("Notification", lang=lang), "body": _("You have a new notification.", lang=lang)}


def _is_consultant_off(row: dict, kind: str | None) -> bool:
	"""The row's reference is a leave application of the MCO type; any lookup trouble reads as no."""
	name = row.get("reference_document_name")
	if kind != "leave" or not name:
		return False
	from future.hr.consultant.policy import mco_leave_type

	mco = mco_leave_type()
	return bool(mco) and frappe.db.get_value("Leave Application", name, "leave_type") == mco


def _title(event: str, kind: str, lang: str, row: dict) -> str:
	# Literal _() calls, one per string, so translation tooling finds each of them.
	if _is_consultant_off(row, kind):
		return {
			"request_new": _("New Consultant Off request", lang=lang),
			"request_approved": _("Consultant Off approved", lang=lang),
			"request_rejected": _("Consultant Off rejected", lang=lang),
		}[event]
	if event == "request_new":
		titles = {
			"leave": _("New leave request", lang=lang),
			"expense": _("New expense claim", lang=lang),
			"shift": _("New shift request", lang=lang),
			"attendance": _("New attendance request", lang=lang),
		}
	elif event == "request_approved":
		titles = {
			"leave": _("Leave request approved", lang=lang),
			"expense": _("Expense claim approved", lang=lang),
			"shift": _("Shift request approved", lang=lang),
			"attendance": _("Attendance request approved", lang=lang),
		}
	else:
		titles = {
			"leave": _("Leave request rejected", lang=lang),
			"expense": _("Expense claim rejected", lang=lang),
			"shift": _("Shift request rejected", lang=lang),
			"attendance": _("Attendance request rejected", lang=lang),
		}
	return titles[kind]
