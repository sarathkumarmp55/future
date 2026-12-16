"""Who may see a Performance Appraisal: HR, System Managers and Management all; an employee their own;
the appraiser, the reporting manager and the HOD (over the department subtree) theirs. Only HR writes
(Desk); the app's changes go through the flow with ignore_permissions."""

import frappe

from future.hr.performance import policy

DOCTYPE = "Performance Appraisal"
READ = (None, "read", "select", "print", "export", "report", "email")


def _unrestricted(user: str) -> bool:
	return policy.is_hr(user) or "System Manager" in frappe.get_roles(user)


def _own(user: str) -> list[str]:
	return frappe.get_all("Employee", filters={"user_id": user}, pluck="name")


def _hod_departments(own: list[str]) -> list[str]:
	"""The departments headed by one of these employees, with every department below them."""
	if not own:
		return []
	names = set()
	for bound in frappe.get_all("Department", filters={"custom_hod": ("in", own)}, fields=["lft", "rgt"]):
		names.update(
			frappe.get_all(
				"Department", filters={"lft": (">=", bound.lft), "rgt": ("<=", bound.rgt)}, pluck="name"
			)
		)
	return sorted(names)


def query_conditions(user: str | None = None) -> str:
	user = user or frappe.session.user
	if _unrestricted(user) or policy.is_management(user):
		return ""
	table = f"`tab{DOCTYPE}`"
	quoted = frappe.db.escape(user)
	mine = f"(select `name` from `tabEmployee` where `user_id` = {quoted})"
	parts = [
		f"{table}.`employee` in {mine}",
		f"{table}.`appraiser_user` = {quoted}",
		f"{table}.`appraiser` in {mine}",
		f"{table}.`employee` in (select `name` from `tabEmployee` where `reports_to` in {mine})",
	]
	departments = _hod_departments(_own(user))
	if departments:
		parts.append(f"{table}.`department` in ({', '.join(frappe.db.escape(d) for d in departments)})")
	return "(" + " or ".join(parts) + ")"


def _in_scope(row, user: str) -> bool:
	own = _own(user)
	if row.employee in own or user == row.appraiser_user or row.appraiser in own:
		return True
	if own and frappe.db.get_value("Employee", row.employee, "reports_to") in own:
		return True
	return bool(row.department) and row.department in _hod_departments(own)


def has_permission(doc, ptype: str | None = None, user: str | None = None, **kwargs) -> bool:
	"""Can only restrict: False denies, True leaves the role rules to decide."""
	user = user or frappe.session.user
	if _unrestricted(user):
		return True
	if ptype not in READ:
		return False
	if policy.is_management(user):
		return True
	name = doc.get("name")
	if not name or not frappe.db.exists(DOCTYPE, name):
		return False
	# read from the database: the doc handed in may have fields stripped
	row = frappe.db.get_value(
		DOCTYPE, name, ["employee", "appraiser", "appraiser_user", "department"], as_dict=True
	)
	return _in_scope(row, user)
