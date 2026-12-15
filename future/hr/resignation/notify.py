"""PWA Notifications for the resignation flow. Messages are short and never carry an RM/HOD remark."""

import frappe

HR_ROLES = ("HR Manager", "HR User")


def hr_users(managers_only: bool = False) -> list[str]:
	"""Enabled users holding HR Manager or HR User (HR Manager only when asked), minus Administrator and Guest."""
	roles = ("HR Manager",) if managers_only else HR_ROLES
	users = frappe.get_all(
		"Has Role",
		filters={"role": ("in", roles), "parenttype": "User"},
		pluck="parent",
		distinct=True,
	)
	if not users:
		return []
	return frappe.get_all(
		"User",
		filters={"name": ("in", users), "enabled": 1},
		pluck="name",
		order_by="name",
	)


def notify(users: list[str], subject: str, doc) -> None:
	"""One PWA Notification per distinct user; empty, Administrator and Guest are skipped."""
	seen = set()
	for user in users or []:
		if not user or user in ("Administrator", "Guest") or user in seen:
			continue
		seen.add(user)
		try:
			frappe.get_doc(
				{
					"doctype": "PWA Notification",
					"from_user": frappe.session.user,
					"to_user": user,
					"message": subject,
					"reference_document_type": "Resignation",
					"reference_document_name": doc.name,
				}
			).insert(ignore_permissions=True)
		except Exception:  # noqa: BLE001
			# a notification never fails the transition
			frappe.log_error(
				title=f"Resignation: could not notify {user} of {doc.name}",
				reference_doctype="Resignation",
				reference_name=doc.name,
			)
