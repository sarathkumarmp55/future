"""Who is an employee's HOD, in one place.

Edfuture names the HOD per employee (Employee.custom_hod): one department (Academics) has many HODs.
Department.custom_hod stays the fallback for employees without one: the department's own, or the
nearest department above it that has one.

An employee named as their own HOD is a head (is_hod), never their own HOD (hod_of skips them, and
the department fallback then applies)."""

import frappe

FIELD = "custom_hod"


def _has_field() -> bool:
	return frappe.get_meta("Employee").has_field(FIELD)


def own_hod(employee: str | None) -> str | None:
	"""Employee.custom_hod when it names someone else; None otherwise."""
	if not employee or not _has_field():
		return None
	hod = frappe.db.get_value("Employee", employee, FIELD)
	return hod if hod and hod != employee else None


def department_hod(department: str | None) -> str | None:
	"""Department.custom_hod of the department, or of its nearest ancestor that has one."""
	if not department or not frappe.get_meta("Department").has_field(FIELD):
		return None
	bounds = frappe.db.get_value("Department", department, ["lft", "rgt"])
	if not bounds:
		return None
	lft, rgt = bounds
	found = frappe.get_all(
		"Department",
		filters={"lft": ("<=", lft), "rgt": (">=", rgt), FIELD: ("is", "set")},
		fields=[FIELD],
		order_by="lft desc",
		limit=1,
	)
	return found[0].get(FIELD) if found else None


def hod_of(employee: str | None, department: str | None = None) -> str | None:
	"""The employee's own HOD, else the department HOD (department: the employee's when not given).
	May be the employee themself only through the department fallback; callers that care check."""
	hod = own_hod(employee)
	if hod:
		return hod
	if department is None and employee:
		department = frappe.db.get_value("Employee", employee, "department")
	return department_hod(department)


def hod_employees() -> set[str]:
	"""Every employee named as HOD: on an Employee (themself included) or on a Department."""
	names = set(frappe.get_all("Department", filters={FIELD: ("is", "set")}, pluck=FIELD))
	if _has_field():
		names.update(frappe.get_all("Employee", filters={FIELD: ("is", "set")}, pluck=FIELD, distinct=True))
	return names


def is_hod(employee: str | None) -> bool:
	if not employee:
		return False
	if frappe.db.exists("Department", {FIELD: employee}):
		return True
	return _has_field() and bool(frappe.db.exists("Employee", {FIELD: employee}))


def members(own: list[str], filters: dict | None = None) -> set[str]:
	"""Employees whose own HOD is one of `own` (never one of `own` themselves), narrowed by filters."""
	if not own or not _has_field():
		return set()
	rows = frappe.get_all("Employee", filters={**(filters or {}), FIELD: ("in", own)}, pluck="name")
	return {name for name in rows if name not in own}
