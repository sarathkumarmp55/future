"""Goals: who may assign, update and close goals, and who an assignment reaches.

Same scope rule as the appraisal (future.hr.performance): RM = Employee.reports_to; HOD =
Department.custom_hod over the department subtree; HR (HR Manager / HR User), System Managers and the
management role named in Future HR Settings act for everyone.
"""

import frappe

from future.hr.performance import policy as base
from future.hr.performance.permissions import _hod_departments, _own

SCOPES = ("Individual", "Team", "Department", "Designation")
# a goal in one of these statuses takes no more updates and is not changed by its assignment
CLOSED = ("Completed", "Archived", "Closed")
MANUAL = "Manual"
ACTIVE = "Active"


def unrestricted(user: str) -> bool:
	return base.is_hr(user) or base.is_management(user) or "System Manager" in frappe.get_roles(user)


def own_employees(user: str) -> list[str]:
	return _own(user)


def hod_departments(user: str) -> list[str]:
	"""The departments the user heads, with every department below them."""
	return _hod_departments(_own(user))


def reportees(user: str) -> list[str]:
	"""The user's active direct reportees (Employee.reports_to), never the user themself."""
	own = _own(user)
	if not own:
		return []
	return frappe.get_all(
		"Employee",
		filters={"reports_to": ("in", own), "status": ACTIVE, "name": ("not in", own)},
		pluck="name",
	)


def hods_of(employee: str) -> list[str]:
	"""The HODs over the employee: the custom_hod of their department and of every department above
	it (the walk-up of appraiser_for, not stopping at the first). Never the employee themself."""
	department = frappe.db.get_value("Employee", employee, "department")
	hods, seen = [], set()
	while department and department not in seen:
		seen.add(department)
		row = frappe.db.get_value("Department", department, ["custom_hod", "parent_department"], as_dict=True)
		if not row:
			break
		if row.custom_hod and row.custom_hod != employee and row.custom_hod not in hods:
			hods.append(row.custom_hod)
		department = row.parent_department
	return hods


def scope_value(doc) -> str | None:
	"""The assignment's value for its scope (Team has none: it is the creator's reportees)."""
	field = {"Individual": "employee", "Department": "department", "Designation": "designation"}
	return doc.get(field[doc.get("scope")]) if doc.get("scope") in field else None


def can_create(user: str, scope: str, value: str | None) -> bool:
	"""HOD: their department (and below), its employees, or a designation within it; RM: Team (their
	direct reportees) or one of their reportees; HR and management: anyone."""
	if scope not in SCOPES:
		return False
	if unrestricted(user):
		return True
	own = _own(user)
	if not own:
		return False
	if scope == "Team":
		return bool(reportees(user))
	if scope == "Individual":
		if not value or value in own:
			return False
		row = frappe.db.get_value("Employee", value, ["reports_to", "department"], as_dict=True)
		if not row:
			return False
		return row.reports_to in own or (bool(row.department) and row.department in hod_departments(user))
	if scope == "Department":
		return bool(value) and value in hod_departments(user)
	# Designation: within the departments the user heads (members() keeps it there)
	return bool(value) and bool(hod_departments(user))


def can_manage(user: str, assignment) -> bool:
	"""May act on an existing assignment (re-apply, add new members): its creator, HR / management, or
	anyone who may create the same assignment."""
	return (
		assignment.created_by_user == user
		or unrestricted(user)
		or can_create(user, assignment.scope, scope_value(assignment))
	)


def can_update(user: str, employee: str) -> bool:
	"""The employee themself, their RM or an HOD over them."""
	own = _own(user)
	if not own:
		return False
	if employee in own:
		return True
	if frappe.db.get_value("Employee", employee, "reports_to") in own:
		return True
	return bool(set(hods_of(employee)) & set(own))


def can_close(user: str, employee: str) -> bool:
	"""An HOD over the employee, or HR."""
	if base.is_hr(user):
		return True
	return bool(set(hods_of(employee)) & set(_own(user)))


def members(doc) -> list[str]:
	"""The active employees an assignment reaches. Group scopes leave out the creator. A Designation
	assignment by anyone but HR / management stays inside the departments its creator heads."""
	user = doc.created_by_user
	own = set(_own(user)) if user else set()
	active = {"status": ACTIVE}
	if doc.scope == "Individual":
		return frappe.get_all("Employee", filters={**active, "name": doc.employee or ""}, pluck="name")
	if doc.scope == "Team":
		names = reportees(user) if user else []
	elif doc.scope == "Department":
		bounds = frappe.db.get_value("Department", doc.department, ["lft", "rgt"], as_dict=True)
		if not bounds:
			return []
		departments = frappe.get_all(
			"Department", filters={"lft": (">=", bounds.lft), "rgt": ("<=", bounds.rgt)}, pluck="name"
		)
		names = frappe.get_all(
			"Employee", filters={**active, "department": ("in", departments)}, pluck="name"
		)
	elif doc.scope == "Designation":
		filters = {**active, "designation": doc.designation or ""}
		if not (user and unrestricted(user)):
			departments = hod_departments(user) if user else []
			if not departments:
				return []
			filters["department"] = ("in", departments)
		names = frappe.get_all("Employee", filters=filters, pluck="name")
	else:
		return []
	return sorted(n for n in names if n not in own)
