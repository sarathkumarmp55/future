"""Goals: who may assign, update and close goals, and who an assignment reaches.

Same scope rule as the appraisal (future.hr.performance): RM = Employee.reports_to; HOD =
Department.custom_hod over the department subtree; HR (HR Manager / HR User), System Managers and the
management role named in Future HR Settings read and act on everyone's goals (unrestricted()).

Who may ASSIGN is decided by goal_setter_roles alone (is_setter): a management user whose role is
not listed there cannot assign, yet keeps the read / visibility rights above. can_manage follows the
same rule: the creator, or whoever may create that assignment, never merely unrestricted().
"""

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce, Sum
from frappe.utils import cint, flt

from future.hr import hod as hod_lookup
from future.hr.goals import scoring
from future.hr.performance import policy as base
from future.hr.performance.permissions import _hod_departments, _own

SCOPES = ("Individual", "Team", "Department", "Designation")
# a goal in one of these statuses takes no more updates and is not changed by its assignment
CLOSED = scoring.CLOSED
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
	"""The HODs over the employee: their own HOD (Employee.custom_hod), then the custom_hod of their
	department and of every department above it (the walk-up of appraiser_for, not stopping at the
	first). Never the employee themself."""
	department = frappe.db.get_value("Employee", employee, "department")
	own = hod_lookup.own_hod(employee)
	hods, seen = ([own] if own else []), set()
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


def setter_roles() -> set[str]:
	"""The roles named in Future HR Settings as goal setters (HR Manager and the management role when
	none are named)."""
	conf = base.settings()
	named = {r.strip() for r in (conf.goal_setter_roles or "").splitlines() if r.strip()}
	if named:
		return named
	return {"HR Manager"} | (
		{conf.performance_management_role} if conf.performance_management_role else set()
	)


def _top(user: str) -> bool:
	return base.is_hr(user) or "System Manager" in frappe.get_roles(user)


def is_setter(user: str) -> bool:
	"""May set goals as a role: HR, a System Manager or a role in goal_setter_roles."""
	return _top(user) or bool(setter_roles() & set(frappe.get_roles(user)))


def management_only(user: str) -> bool:
	"""Has the management role but is neither HR nor a System Manager."""
	return base.is_management(user) and not _top(user)


def hods_only(user: str) -> bool:
	"""Management-only setters reach HODs only (while the setting is on)."""
	return bool(cint(base.settings().goal_management_hods_only)) and management_only(user)


def hod_employees() -> set[str]:
	"""Every employee named as HOD (on an Employee or a Department)."""
	return hod_lookup.hod_employees()


def is_hod(employee: str) -> bool:
	return employee in hod_employees()


def hod_reportees(user: str) -> list[str]:
	hods = hod_employees()
	return [e for e in reportees(user) if e in hods]


def can_create(user: str, scope: str, value: str | None) -> bool:
	"""HR, System Managers and the setter roles: anyone, except that a management-only setter reaches
	HODs only (an HOD, or a Team with an HOD among their reportees). Others: nothing, unless
	goal_rm_hod_assign is on, which brings back the RM / HOD rules: HOD: their department (and
	below), its employees, or a designation within it; RM: Team or one of their reportees."""
	if scope not in SCOPES:
		return False
	if is_setter(user):
		if not hods_only(user):
			return True
		if scope == "Individual":
			return bool(value) and is_hod(value)
		return scope == "Team" and bool(hod_reportees(user))
	if not cint(base.settings().goal_rm_hod_assign):
		return False
	return _can_create_as_rm_hod(user, scope, value)


def _can_create_as_rm_hod(user: str, scope: str, value: str | None) -> bool:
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


def weight_totals(employees: list[str], start, exclude_assignment: str | None = None) -> dict[str, float]:
	"""Per employee, the weights of their goals (not Archived) in the quarter that holds `start`,
	in one query."""
	if not employees:
		return {}
	first, last = scoring.quarter_bounds(frappe.utils.getdate(start))
	goal = frappe.qb.DocType("Goal")
	query = (
		frappe.qb.from_(goal)
		.select(goal.employee, Sum(Coalesce(goal.custom_weight, 0)).as_("total"))
		.where(goal.employee.isin(list(employees)))
		.where(goal.status != "Archived")
		.where(goal.start_date <= last)
		.where(goal.end_date.isnull() | (goal.end_date >= first))
		.groupby(goal.employee)
	)
	if exclude_assignment:
		query = query.where(goal.custom_assignment.isnull() | (goal.custom_assignment != exclude_assignment))
	totals = {e: 0.0 for e in employees}
	for row in query.run(as_dict=True):
		totals[row.employee] = flt(row.total)
	return totals


def weight_total(employee: str, start, end=None, exclude_assignment: str | None = None) -> float:
	"""The weights of the employee's goals (not Archived) in the quarter that holds `start`."""
	return weight_totals([employee], start, exclude_assignment)[employee]


def check_weight(doc) -> None:
	"""A goal weight that takes an employee's quarter past 100%: Warn shows a message, Block refuses."""
	weight = flt(doc.get("weight"))
	if weight <= 0 or not doc.get("start_date"):
		return
	staff = members(doc)
	over = []
	for employee, existing in weight_totals(staff, doc.start_date, doc.name).items():
		total = existing + weight
		if total > 100:
			name = frappe.db.get_value("Employee", employee, "employee_name") or employee
			over.append(
				_("{0}: the goal weights for this quarter would be {1}% (more than 100%).").format(
					name, f"{total:g}"
				)
			)
	if not over:
		return
	message = "<br>".join(over)
	if base.settings().goal_weight_rule == "Block":
		frappe.throw(message, title=_("Goal weights"))
	frappe.msgprint(message, title=_("Goal weights"), indicator="orange")


def can_manage(user: str, assignment) -> bool:
	"""May act on an existing assignment (re-apply, add new members): its creator, or anyone who may
	create the same assignment (HR, System Managers and goal setters, within their limits)."""
	return assignment.created_by_user == user or can_create(user, assignment.scope, scope_value(assignment))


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


def can_ask(user: str, doc) -> bool:
	"""Ask details on an open goal: whoever set it (custom_assigned_by), HR or management."""
	if doc.status in CLOSED:
		return False
	return (bool(doc.custom_assigned_by) and doc.custom_assigned_by == user) or unrestricted(user)


def can_answer_role(user: str, doc) -> bool:
	"""The goal's owner, or an HOD over them."""
	own = set(_own(user))
	return bool(own) and (doc.employee in own or bool(set(hods_of(doc.employee)) & own))


def open_query(doc):
	"""The latest unanswered query row, or None."""
	for row in reversed(doc.get("custom_queries") or []):
		if not row.answer:
			return row
	return None


def can_answer(user: str, doc) -> bool:
	"""Owner or an HOD over them, with a question waiting."""
	return open_query(doc) is not None and can_answer_role(user, doc)


def members(doc) -> list[str]:
	"""The active employees an assignment reaches. Group scopes leave out the creator. A Designation
	assignment by anyone but HR / management stays inside the departments its creator heads."""
	user = doc.created_by_user
	own = set(_own(user)) if user else set()
	active = {"status": ACTIVE}
	if doc.scope == "Individual":
		return frappe.get_all("Employee", filters={**active, "name": doc.employee or ""}, pluck="name")
	if doc.scope == "Team":
		names = (hod_reportees(user) if hods_only(user) else reportees(user)) if user else []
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
