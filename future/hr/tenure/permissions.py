"""Who may see a Tenure Review: HR and System Managers all; a reporting manager or HOD only the
reviews assigned to them; the employee never their own."""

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
		f"((`tabTenure Review`.`rm_user` = {quoted} or `tabTenure Review`.`hod_user` = {quoted})"
		f" and `tabTenure Review`.`employee` not in"
		f" (select `name` from `tabEmployee` where `user_id` = {quoted}))"
	)


def has_permission(doc, ptype: str | None = None, user: str | None = None, **kwargs) -> bool:
	"""Can only restrict: False denies, True leaves the role rules to decide. An RM or HOD never writes."""
	user = user or frappe.session.user
	if _unrestricted(user):
		return True
	name = doc.get("name")
	if not name or not frappe.db.exists("Tenure Review", name):
		return True
	# read from the database: the doc handed in may have its permlevel fields stripped
	row = frappe.db.get_value("Tenure Review", name, ["employee", "rm_user", "hod_user"], as_dict=True)
	if user == frappe.db.get_value("Employee", row.employee, "user_id"):
		return False
	if user not in (row.rm_user, row.hod_user):
		return False
	return ptype in (None, "read", "select")
