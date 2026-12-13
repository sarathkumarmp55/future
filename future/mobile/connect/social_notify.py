"""In-app notifications of the social wall: the same PWA Notification as the approval chain
(chain._notify_new_approver), which the notifications mirror turns into a push."""

import frappe
from frappe import _, bold

MODERATOR_ROLES = ("HR Manager",)


def _notify(from_user: str, to_user: str, message: str, post: str, doctype: str = "Social Post") -> None:
	if not to_user or to_user == from_user:
		return
	frappe.get_doc(
		{
			"doctype": "PWA Notification",
			"from_user": from_user,
			"to_user": to_user,
			"message": message,
			"reference_document_type": doctype,
			"reference_document_name": post,
		}
	).insert(ignore_permissions=True)


def moderators() -> list[str]:
	users = frappe.get_all(
		"Has Role",
		filters={"role": ("in", MODERATOR_ROLES), "parenttype": "User"},
		pluck="parent",
		distinct=True,
		ignore_permissions=True,
	)
	return [
		u
		for u in users
		if u not in ("Administrator", "Guest") and frappe.db.get_value("User", u, "enabled")
	]


def notify_moderators(post) -> None:
	who = bold(frappe.db.get_value("Employee", post.employee, "employee_name") or post.user)
	for user in moderators():
		_notify(post.user, user, _("{0} posted on the social wall and it awaits approval.").format(who), post.name)


def notify_author(post) -> None:
	"""Tell the author how HR decided (not when HR decided on their own post)."""
	if post.status == "Approved":
		message = _("Your post was approved.")
	else:
		message = _("Your post was rejected: {0}").format(post.rejection_reason or "")
	_notify(frappe.session.user, post.user, message, post.name)
