"""Who may see a Resignation: HR and System Managers all; everyone else only their own, or the
ones assigned to them as reporting manager or HOD."""

import frappe

UNRESTRICTED = ("HR Manager", "HR User", "System Manager")


def _unrestricted(user: str) -> bool:
	return user == "Administrator" or bool(set(frappe.get_roles(user)) & set(UNRESTRICTED))


def query_conditions(user: str | None = None) -> str:
	user = user or frappe.session.user
	if _unrestricted(user):
		return ""
	quoted = frappe.db.escape(user)
	return (
		f"(`tabResignation`.`employee` in (select `name` from `tabEmployee` where `user_id` = {quoted})"
		f" or `tabResignation`.`rm_user` = {quoted} or `tabResignation`.`hod_user` = {quoted})"
	)


def has_permission(doc, ptype: str | None = None, user: str | None = None, **kwargs) -> bool:
	"""Can only restrict: False denies, True leaves the role rules to decide."""
	user = user or frappe.session.user
	if _unrestricted(user):
		return True
	name = doc.get("name")
	if not name or not frappe.db.exists("Resignation", name):
		return True
	# read from the database: the doc handed in may have its permlevel fields stripped
	row = frappe.db.get_value("Resignation", name, ["employee", "rm_user", "hod_user"], as_dict=True)
	own = frappe.db.get_value("Employee", row.employee, "user_id")
	return user in (own, row.rm_user, row.hod_user)
