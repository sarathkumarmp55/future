"""Notifications of the appraisal flow (existing PWA inbox and push). Short and never carry a rating or a
comment; a send-back carries HR's reason, which is meant for the person it goes back to."""

import frappe
from frappe.utils import formatdate, get_datetime, getdate, nowdate

from future.hr.resignation import notify as base


def employee_user(doc) -> str | None:
	return frappe.db.get_value("Employee", doc.employee, "user_id")


def appraiser_user(doc) -> str | None:
	if doc.appraiser_user:
		return doc.appraiser_user
	return doc.appraiser and frappe.db.get_value("Employee", doc.appraiser, "user_id")


def window_open(doc) -> None:
	base.notify([employee_user(doc)], f"Your appraisal is open: {doc.appraisal_cycle}", doc)


def ready_for_appraiser(doc) -> None:
	"""To the appraiser; to HR when there is none yet (they set one)."""
	user = appraiser_user(doc)
	users = [user] if user else base.hr_users()
	base.notify(users, f"Appraisal ready for your evaluation: {doc.employee_name}", doc)


def evaluated(doc) -> None:
	base.notify(base.hr_users(), f"Appraisal evaluated: {doc.employee_name}", doc)


def sent_back(doc, user: str | None, reason: str) -> None:
	base.notify([user], f"Appraisal sent back: {reason}", doc)


def completed(doc) -> None:
	base.notify([employee_user(doc)], "Your appraisal is complete", doc)


def reminder_subject(end_date) -> str:
	return f"Appraisal due by {formatdate(end_date)}"


def remind(doc, user: str | None, end_date, day=None) -> bool:
	"""At most one reminder per user per appraisal per day. True when one was sent."""
	if not user:
		return False
	subject = reminder_subject(end_date)
	if frappe.db.exists(
		"PWA Notification",
		{
			"to_user": user,
			"reference_document_type": doc.doctype,
			"reference_document_name": doc.name,
			"message": subject,
			"creation": (">=", get_datetime(getdate(day or nowdate()))),
		},
	):
		return False
	base.notify([user], subject, doc)
	return True
