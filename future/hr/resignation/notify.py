"""PWA Notifications for the resignation and tenure flows. Messages are short and never carry an RM/HOD remark."""

import frappe

HR_ROLES = ("HR Manager", "HR User")
EXCLUDED = ("Administrator", "Guest")
SAVEPOINT = "resignation_notify"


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
		filters={"name": ("in", [u for u in users if u not in EXCLUDED]), "enabled": 1},
		pluck="name",
		order_by="name",
	)


def notify(users: list[str], subject: str, doc) -> None:
	"""One PWA Notification per distinct user; empty, Administrator and Guest are skipped."""
	seen = set()
	for user in users or []:
		if not user or user in EXCLUDED or user in seen:
			continue
		seen.add(user)
		frappe.db.savepoint(SAVEPOINT)
		try:
			frappe.get_doc(
				{
					"doctype": "PWA Notification",
					"from_user": frappe.session.user,
					"to_user": user,
					"message": subject,
					"reference_document_type": doc.doctype,
					"reference_document_name": doc.name,
				}
			).insert(ignore_permissions=True)
		except (frappe.ValidationError, frappe.DoesNotExistError):
			# a notification that cannot be made never fails the transition; a database error does
			frappe.db.rollback(save_point=SAVEPOINT)
			frappe.log_error(
				title=f"{doc.doctype}: could not notify {user} of {doc.name}",
				reference_doctype=doc.doctype,
				reference_name=doc.name,
			)
