"""Copy and notifications for Tenure Reviews. Short plain English; a remark is never included."""

import frappe
from frappe.utils import formatdate, get_datetime, getdate, nowdate

from future.hr.resignation import notify as resignation_notify

DIGEST_PREFIX = "Tenure reviews:"
DIGEST_MAX_LINES = 10


def due_message(doc) -> str:
	return f"{doc.employee_name}'s {doc.review_type} review is due on {formatdate(doc.milestone_date)}."


def no_manager_message(doc) -> str:
	return f"No manager could be reached for {doc.employee_name}'s {doc.review_type} review."


def reminder_message(doc) -> str:
	return f"Reminder: {due_message(doc)}"


def recommender(doc, user: str, message: str) -> None:
	resignation_notify.notify([user], message, doc)


def hr_managers(doc, message: str) -> None:
	resignation_notify.notify(resignation_notify.hr_users(managers_only=True), message, doc)


def digest_line(doc) -> str:
	return (
		f"{doc.employee_name}: {doc.review_type} review, due {formatdate(doc.milestone_date)} ({doc.status})"
	)


def new_line(doc) -> str:
	return f"New: {doc.employee_name}'s {doc.review_type} review, due {formatdate(doc.milestone_date)}"


def hr_digest(lines: list[str], day=None) -> None:
	"""One notification per HR Manager per day, however often the job runs."""
	if not lines:
		return
	title = f"{DIGEST_PREFIX} {len(lines)} need attention"
	message = "\n".join([title, *lines[:DIGEST_MAX_LINES]])
	day_start = get_datetime(getdate(day or nowdate()))
	stub = frappe._dict(doctype="Tenure Review", name=None)
	for user in resignation_notify.hr_users(managers_only=True):
		if frappe.db.exists(
			"PWA Notification",
			{"to_user": user, "message": ("like", f"{DIGEST_PREFIX}%"), "creation": (">=", day_start)},
		):
			continue
		resignation_notify.notify([user], message, stub)
