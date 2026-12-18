"""Notifications of goals (existing PWA inbox and push)."""

import frappe

from future.hr.resignation import notify as base


def _user(employee: str | None) -> str | None:
	return frappe.db.get_value("Employee", employee, "user_id") if employee else None


def asked(doc) -> None:
	base.notify([_user(doc.employee)], f"Details asked on your goal: {doc.goal_name}", doc)


def answered(doc, asker: str | None) -> None:
	base.notify([asker], f"Answer on goal {doc.goal_name} ({doc.employee_name})", doc)


def update_due(doc, month: str, users: list[str]) -> list[str]:
	"""Remind the users to update the goal for the month; skips anyone already reminded for it.
	Returns the users notified."""
	subject = f"Update due: {doc.goal_name} ({month})"
	fresh = [
		u
		for u in dict.fromkeys(users)
		if u
		and not frappe.db.exists(
			"PWA Notification",
			{
				"to_user": u,
				"reference_document_type": doc.doctype,
				"reference_document_name": doc.name,
				"message": subject,
			},
		)
	]
	base.notify(fresh, subject, doc)
	return fresh
