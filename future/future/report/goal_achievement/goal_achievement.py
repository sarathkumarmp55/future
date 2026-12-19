"""Goal Achievement: every goal the user may see, with target, achieved, % achieved, deadline, status and
whether it is overdue (past its end date and not closed).

Who sees what follows the goals rules (future.hr.goals.permissions.goal_query_conditions: own, direct
reportees, departments headed, everyone for HR / management), not Desk User Permissions, which HRMS
sets to the user's own Employee and its reports_to subtree and would hide a department from its HOD."""

import frappe
from frappe import _
from frappe.utils import flt, getdate, today

from future.hr.goals import policy, scoring
from future.hr.goals.permissions import goal_query_conditions
from future.hr.performance.policy import require_enabled


def execute(filters=None):
	filters = frappe._dict(filters or {})
	require_enabled("goals")
	frappe.has_permission("Goal", "report", throw=True)
	return _columns(), _data(filters)


def _columns() -> list[dict]:
	return [
		{
			"fieldname": "employee",
			"label": _("Employee"),
			"fieldtype": "Link",
			"options": "Employee",
			"width": 200,
		},
		{
			"fieldname": "department",
			"label": _("Department"),
			"fieldtype": "Link",
			"options": "Department",
			"width": 160,
		},
		{
			"fieldname": "designation",
			"label": _("Designation"),
			"fieldtype": "Link",
			"options": "Designation",
			"width": 150,
		},
		{"fieldname": "goal", "label": _("Goal"), "fieldtype": "Link", "options": "Goal", "width": 200},
		{"fieldname": "source", "label": _("Source"), "fieldtype": "Data", "width": 110},
		{"fieldname": "unit", "label": _("Unit"), "fieldtype": "Data", "width": 100},
		{"fieldname": "target", "label": _("Target"), "fieldtype": "Float", "width": 110},
		{"fieldname": "achieved", "label": _("Achieved"), "fieldtype": "Float", "width": 110},
		{"fieldname": "percent", "label": _("% Achieved"), "fieldtype": "Percent", "width": 110},
		{"fieldname": "deadline", "label": _("Deadline"), "fieldtype": "Date", "width": 110},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 110},
		{"fieldname": "overdue", "label": _("Overdue"), "fieldtype": "Data", "width": 90},
		{"fieldname": "weight", "label": _("Weight"), "fieldtype": "Float", "width": 80},
		{"fieldname": "colour", "label": _("Colour"), "fieldtype": "Data", "width": 90},
		{"fieldname": "result", "label": _("Result"), "fieldtype": "Data", "width": 110},
		{"fieldname": "next_step", "label": _("Next Step"), "fieldtype": "Data", "width": 200},
		{"fieldname": "employee_score", "label": _("Employee Score"), "fieldtype": "Float", "width": 120},
	]


def _data(filters) -> list[dict]:
	conditions = [["is_group", "=", 0]]
	if filters.get("status"):
		conditions.append(["status", "=", filters.status])
	if filters.get("to_date"):
		conditions.append(["start_date", "<=", filters.to_date])
	or_conditions = None
	if filters.get("from_date"):
		or_conditions = [["end_date", ">=", filters.from_date], ["end_date", "is", "not set"]]
	if filters.get("department"):
		conditions.append(["employee", "in", _employees_in(filters.department) or [""]])
	visible = goal_query_conditions(frappe.session.user)
	if visible:
		conditions.append(
			["name", "in", frappe.db.sql_list(f"select `name` from `tabGoal` where {visible}") or [""]]
		)
	goals = frappe.get_all(
		"Goal",
		filters=conditions,
		or_filters=or_conditions,
		fields=[
			"name",
			"employee",
			"goal_name",
			"custom_source",
			"custom_unit",
			"custom_target_value",
			"custom_achieved_value",
			"end_date",
			"status",
			"start_date",
			"progress",
			"custom_weight",
			"custom_result",
			"custom_next_step",
		],
		order_by="end_date, employee, name",
		limit_page_length=0,
	)
	employees = {
		e.name: e
		for e in frappe.get_all(
			"Employee",
			filters={"name": ("in", list({g.employee for g in goals}) or [""])},
			fields=["name", "department", "designation"],
		)
	}
	day = getdate(today())
	amber = scoring.amber_gap()
	scores = {}
	for employee in {g.employee for g in goals}:
		scores[employee] = scoring.score([g for g in goals if g.employee == employee])["score"]
	rows = []
	for goal in goals:
		emp = employees.get(goal.employee) or frappe._dict()
		target, achieved = flt(goal.custom_target_value), flt(goal.custom_achieved_value)
		overdue = bool(goal.end_date) and getdate(goal.end_date) < day and goal.status not in policy.CLOSED
		rows.append(
			{
				"employee": goal.employee,
				"department": emp.department,
				"designation": emp.designation,
				"goal": goal.name,
				"goal_name": goal.goal_name,
				"source": goal.custom_source,
				"unit": goal.custom_unit,
				"target": target,
				"achieved": achieved,
				"percent": flt(achieved / target * 100, 2) if target > 0 else None,
				"deadline": goal.end_date,
				"status": goal.status,
				"overdue": _("Yes") if overdue else _("No"),
				"weight": flt(goal.custom_weight),
				"colour": scoring.rag(goal, amber=amber),
				"result": goal.custom_result,
				"next_step": goal.custom_next_step,
				"employee_score": scores.get(goal.employee),
			}
		)
	return rows


def _employees_in(department: str) -> list[str]:
	"""The employees of the department and every department below it."""
	bounds = frappe.db.get_value("Department", department, ["lft", "rgt"], as_dict=True)
	if not bounds:
		return []
	departments = frappe.get_all(
		"Department", filters={"lft": (">=", bounds.lft), "rgt": ("<=", bounds.rgt)}, pluck="name"
	)
	return frappe.get_all("Employee", filters={"department": ("in", departments)}, pluck="name")
