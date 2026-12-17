"""Notifications of the MRF flow (existing PWA inbox and push). HR here is the HR Managers, who decide;
the past-TAT alert goes to all of HR (the recruitment team works the approved MRFs)."""

import frappe

from future.hr.mrf.permissions import requester_user
from future.hr.resignation import notify as base

PAST_TAT = "MRF past TAT: {0}"


def submitted(doc) -> None:
	base.notify(base.hr_users(managers_only=True), f"New MRF: {doc.designation} ({doc.no_of_positions})", doc)


def clarification_asked(doc) -> None:
	base.notify([requester_user(doc)], "Clarification needed on your MRF", doc)


def answered(doc) -> None:
	base.notify(base.hr_users(managers_only=True), "MRF clarification answered", doc)


def approved(doc) -> None:
	base.notify([requester_user(doc)], "Your MRF was approved", doc)


def rejected(doc, reason: str) -> None:
	base.notify([requester_user(doc)], f"Your MRF was rejected: {reason}", doc)


def past_tat(doc) -> bool:
	"""Once per requisition, ever: True when the alert was sent now."""
	subject = PAST_TAT.format(doc.designation)
	if frappe.db.exists(
		"PWA Notification",
		{"reference_document_type": doc.doctype, "reference_document_name": doc.name, "message": subject},
	):
		return False
	base.notify(base.hr_users(), subject, doc)
	return True
