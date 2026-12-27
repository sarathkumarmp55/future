"""Who may see a Performance Appraisal: HR, System Managers and Management all; an employee their own;
the appraiser, the reporting manager and the HOD (Employee.custom_hod, or over the department subtree) theirs. The appraisee
opens their own only once Completed, unless appraisal_show_appraiser_before_completed is on. Only HR writes
(Desk); the app's changes go through the flow with ignore_permissions."""

import frappe
from frappe.utils import cint

from future.hr import hod as hod_lookup
from future.hr.performance import policy

DOCTYPE = "Performance Appraisal"
ROW = "Performance Appraisal Row"
COMPLETED = "Completed"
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


def _hides_own(conf=None) -> bool:
	"""The appraisee does not open their own appraisal (appraiser ratings, scores, comments) before
	Completed unless the setting shows them; the app serves its own filtered view instead. conf: the
	settings when already read."""
	return not cint((conf or policy.settings()).appraisal_show_appraiser_before_completed)


def _is_management(user: str, conf) -> bool:
	"""policy.is_management on settings already read: each check reads the settings once."""
	role = conf.performance_management_role
	return bool(role) and role in frappe.get_roles(user)


def query_conditions(user: str | None = None) -> str:
	user = user or frappe.session.user
	if _unrestricted(user):
		return ""
	conf = policy.settings()
	table = f"`tab{DOCTYPE}`"
	quoted = frappe.db.escape(user)
	mine = f"(select `name` from `tabEmployee` where `user_id` = {quoted})"
	own_rule = (
		f"({table}.`employee` not in {mine} or {table}.`status` = {frappe.db.escape(COMPLETED)})"
		if _hides_own(conf)
		else ""
	)
	if _is_management(user, conf):
		return own_rule
	parts = [
		f"{table}.`employee` in {mine}",
		f"{table}.`appraiser_user` = {quoted}",
		f"{table}.`appraiser` in {mine}",
		f"{table}.`employee` in (select `name` from `tabEmployee` where `reports_to` in {mine})",
	]
	if hod_lookup._has_field():
		parts.append(f"{table}.`employee` in (select `name` from `tabEmployee` where `custom_hod` in {mine})")
	departments = _hod_departments(_own(user))
	if departments:
		parts.append(f"{table}.`department` in ({', '.join(frappe.db.escape(d) for d in departments)})")
	scope = "(" + " or ".join(parts) + ")"
	return f"({own_rule} and {scope})" if own_rule else scope


def row_query_conditions(user: str | None = None, doctype: str | None = None) -> str:
	"""Performance Appraisal Row (the ratings): only the rows of appraisals the user may read, so the
	appraisee lists no appraiser rating before Completed (when the parent hides it) and nobody lists
	another's rows."""
	condition = query_conditions(user)
	if not condition:
		return ""
	table = f"`tab{ROW}`"
	return (
		f"({table}.`parenttype` = {frappe.db.escape(DOCTYPE)} and {table}.`parent` in "
		f"(select `name` from `tab{DOCTYPE}` where {condition}))"
	)


def _in_scope(row, user: str) -> bool:
	own = _own(user)
	if row.employee in own or user == row.appraiser_user or row.appraiser in own:
		return True
	if own and frappe.db.get_value("Employee", row.employee, "reports_to") in own:
		return True
	if row.employee in hod_lookup.members(own):
		return True
	return bool(row.department) and row.department in _hod_departments(own)


def has_permission(doc, ptype: str | None = None, user: str | None = None, **kwargs) -> bool:
	"""Can only restrict: False denies, True leaves the role rules to decide."""
	user = user or frappe.session.user
	if _unrestricted(user):
		return True
	if ptype not in READ:
		return False
	name = doc.get("name")
	if not name or not frappe.db.exists(DOCTYPE, name):
		return False
	# read from the database: the doc handed in may have fields stripped
	row = frappe.db.get_value(
		DOCTYPE, name, ["employee", "appraiser", "appraiser_user", "department", "status"], as_dict=True
	)
	conf = policy.settings()
	if row.status != COMPLETED and row.employee in _own(user) and _hides_own(conf):
		return False
	if _is_management(user, conf):
		return True
	return _in_scope(row, user)
