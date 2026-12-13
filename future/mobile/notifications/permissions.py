"""PWA Notification: each user reads their own rows only (Plan 5 N4). HRMS grants Employee read on
every row and filters only in its PWA, so without this any employee could list everyone's
notifications over REST. Administrator and System Manager (desk support) see all.

HRMS's own paths are unaffected: its inserts use ignore_permissions, and its unread count and
mark-all-read go straight to the database for the session user's rows."""

import frappe

UNRESTRICTED_ROLE = "System Manager"


def _unrestricted(user: str) -> bool:
	return user == "Administrator" or UNRESTRICTED_ROLE in frappe.get_roles(user)


def pwa_notification_query(user: str | None = None) -> str:
	"""permission_query_conditions hook: list views and get_list see the user's own rows."""
	user = user or frappe.session.user
	if _unrestricted(user):
		return ""
	return f"`tabPWA Notification`.`to_user` = {frappe.db.escape(user)}"


def pwa_notification_has_permission(doc, ptype=None, user=None) -> bool:
	"""has_permission hook: a row is the user's own, or the user is unrestricted."""
	user = user or frappe.session.user
	return _unrestricted(user) or doc.get("to_user") == user
