"""Who sees Goals and Goal Assignments (Desk and /api/resource).

HRMS Goal has no rule of its own beyond role rights (Employee may read and write every goal), so:
- Goal: HR, System Managers and management see all; others their own goals, their direct reportees'
  and those of the departments they head (and below). A goal from an assignment changes only through
  the goals flow (future.hr.goals.flow), so non-HR users cannot write it directly. Other HRMS goals
  keep the role rights within that scope.
- Goal Assignment: HR, System Managers and management see all; others the assignments they made.
  Creating one is checked in its validate (policy.can_create).
- Management (neither HR nor a System Manager) reads everything but changes only what it may manage
  (policy.can_manage on the assignment; for a goal, on its assignment; a goal with none: the scope rule).
"""

import frappe

from future.hr.goals import policy

READ = (None, "read", "select", "print", "export", "report", "email")


def goal_query_conditions(user: str | None = None) -> str:
	user = user or frappe.session.user
	if policy.unrestricted(user):
		return ""
	col = "`tabGoal`.`employee`"
	mine = f"(select `name` from `tabEmployee` where `user_id` = {frappe.db.escape(user)})"
	parts = [
		f"{col} in {mine}",
		f"{col} in (select `name` from `tabEmployee` where `reports_to` in {mine})",
	]
	departments = policy.hod_departments(user)
	if departments:
		listed = ", ".join(frappe.db.escape(d) for d in departments)
		parts.append(f"{col} in (select `name` from `tabEmployee` where `department` in ({listed}))")
	return "(" + " or ".join(parts) + ")"


def update_query_conditions(user: str | None = None, doctype: str | None = None) -> str:
	"""Goal Update (progress rows): only the rows of goals the user may read."""
	condition = goal_query_conditions(user)
	if not condition:
		return ""
	return (
		"(`tabGoal Update`.`parenttype` = 'Goal' and `tabGoal Update`.`parent` in "
		f"(select `name` from `tabGoal` where {condition}))"
	)


def _goal_in_scope(employee: str, user: str) -> bool:
	own = policy.own_employees(user)
	if not own or not employee:
		return False
	if employee in own or frappe.db.get_value("Employee", employee, "reports_to") in own:
		return True
	department = frappe.db.get_value("Employee", employee, "department")
	return bool(department) and department in policy.hod_departments(user)


def goal_has_permission(doc, ptype: str | None = None, user: str | None = None, **kwargs) -> bool:
	"""Can only restrict: False denies, True leaves the role rules to decide."""
	user = user or frappe.session.user
	management = policy.management_only(user)
	if policy.unrestricted(user) and (not management or ptype in READ):
		return True
	name = doc.get("name")
	if not name or not frappe.db.exists("Goal", name):
		return True  # a new goal: HRMS's role rules and validate apply
	row = frappe.db.get_value("Goal", name, ["employee", "custom_assignment"], as_dict=True)
	if management and row.custom_assignment:
		return _manages(user, row.custom_assignment)
	if not _goal_in_scope(row.employee, user):
		return False
	return ptype in READ or not row.custom_assignment


def _manages(user: str, assignment: str) -> bool:
	doc = frappe.db.get_value(
		"Goal Assignment",
		assignment,
		["name", "created_by_user", "scope", "employee", "department", "designation"],
		as_dict=True,
	)
	return bool(doc) and policy.can_manage(user, doc)


def assignment_query_conditions(user: str | None = None) -> str:
	user = user or frappe.session.user
	if policy.unrestricted(user):
		return ""
	return f"`tabGoal Assignment`.`created_by_user` = {frappe.db.escape(user)}"


def assignment_has_permission(doc, ptype: str | None = None, user: str | None = None, **kwargs) -> bool:
	user = user or frappe.session.user
	management = policy.management_only(user)
	if policy.unrestricted(user) and (not management or ptype in READ):
		return True
	name = doc.get("name")
	if not name or not frappe.db.exists("Goal Assignment", name):
		return True  # a new assignment: validate checks policy.can_create
	if management:
		return _manages(user, name)
	return frappe.db.get_value("Goal Assignment", name, "created_by_user") == user
