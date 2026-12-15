"""My Team: who a user manages in Future Connect.

An employee is in a user's team when the user is their reporting manager, their leave approver, or
the HOD of their department (or of a department below it). HR Managers see everyone while
Future Connect Settings.team_hr_sees_all is on. Left employees and the user themself are never members.
"""

from collections import Counter
from datetime import date

import frappe
from frappe import _
from frappe.utils import add_days, cint, getdate, nowdate

from future.mobile.connect import community
from future.mobile.connect.context import connect_api, get_settings

OFF_STATUSES = ("holiday", "week_off")


def _own_employees(user: str) -> list[str]:
	return frappe.get_all("Employee", filters={"user_id": user}, pluck="name")


def team_of(user: str) -> list[str]:
	"""Employee names in the user's team, sorted by employee_name."""
	own = _own_employees(user)
	base = {"status": "Active"}
	if own:
		base["name"] = ("not in", own)

	members: set[str] = set()
	if get_settings().team_hr_sees_all and "HR Manager" in frappe.get_roles(user):
		members.update(frappe.get_all("Employee", filters=base, pluck="name"))
	else:
		if own:
			members.update(
				frappe.get_all("Employee", filters={**base, "reports_to": ("in", own)}, pluck="name")
			)
		members.update(frappe.get_all("Employee", filters={**base, "leave_approver": user}, pluck="name"))
		if own:
			bounds = frappe.get_all("Department", filters={"custom_hod": ("in", own)}, fields=["lft", "rgt"])
			for bound in bounds:
				departments = frappe.get_all(
					"Department", filters={"lft": (">=", bound.lft), "rgt": ("<=", bound.rgt)}, pluck="name"
				)
				members.update(
					frappe.get_all(
						"Employee", filters={**base, "department": ("in", departments)}, pluck="name"
					)
				)
	if not members:
		return []
	return frappe.get_all(
		"Employee",
		filters={"name": ("in", list(members))},
		order_by="employee_name asc, name asc",
		pluck="name",
	)


def in_team(user: str, employee: str) -> bool:
	return employee in team_of(user)


def require_member(employee: str) -> None:
	"""Raises PermissionError unless the employee is in the session user's team."""
	if not in_team(frappe.session.user, employee):
		frappe.throw(_("This employee is not in your team."), frappe.PermissionError)


def team_size(user: str) -> int:
	return len(team_of(user))


def _holiday_lists(employees: list[str], day: date) -> dict[str, list[str]]:
	"""holiday list -> employees on it for [day]. HRMS 16 resolves lists from Holiday List Assignments, so
	all assignments are read in one query; HRMS 15 falls back to the Employee/Company default per employee."""
	try:
		from hrms.utils.holiday_list import (
			get_holiday_list_assignments,
			resolve_holiday_list_assignment,
		)
	except ImportError:
		from erpnext.setup.doctype.employee.employee import (
			get_holiday_list_for_employee,
		)

		by_list: dict[str, list[str]] = {}
		for employee in employees:
			holiday_list = get_holiday_list_for_employee(employee, raise_exception=False)
			if holiday_list:
				by_list.setdefault(holiday_list, []).append(employee)
		return by_list

	company_of = dict(
		frappe.get_all(
			"Employee", filters={"name": ("in", employees)}, fields=["name", "company"], as_list=True
		)
	)
	assignments = get_holiday_list_assignments([*employees, *set(company_of.values())])
	by_list = {}
	for employee in employees:
		company = company_of.get(employee)
		assignment = resolve_holiday_list_assignment(
			assignments.get(employee, []), assignments.get(company, []), day
		)
		if assignment:
			by_list.setdefault(assignment.holiday_list, []).append(employee)
	return by_list


def _holiday_kinds(employees: list[str], day: date) -> dict[str, str]:
	"""employee -> "holiday" / "week_off" for those whose holiday list has [day]; one query per list."""
	kinds: dict[str, str] = {}
	for holiday_list, members in _holiday_lists(employees, day).items():
		row = frappe.db.get_value(
			"Holiday", {"parent": holiday_list, "holiday_date": day}, "weekly_off", as_dict=True
		)
		if row:
			kind = "week_off" if cint(row.weekly_off) else "holiday"
			kinds.update(dict.fromkeys(members, kind))
	return kinds


def today_status(employees: list[str], day: date) -> dict[str, str]:
	"""Each employee's status on [day]: on_leave, half_day_leave, holiday, week_off, present, absent or
	not_punched, in that priority. Batch queries only: leaves, checkins, attendance, holiday lists."""
	if not employees:
		return {}
	leaves = frappe.get_all(
		"Leave Application",
		filters={
			"employee": ("in", employees),
			"docstatus": 1,
			"status": "Approved",
			"from_date": ("<=", day),
			"to_date": (">=", day),
		},
		fields=["employee", "half_day", "half_day_date"],
	)
	leave_kind: dict[str, str] = {}
	for row in leaves:
		is_half = cint(row.half_day) and row.half_day_date and getdate(row.half_day_date) == day
		if is_half:
			leave_kind.setdefault(row.employee, "half_day_leave")
		else:
			leave_kind[row.employee] = "on_leave"
	checkins = {
		row.employee
		for row in frappe.get_all(
			"Employee Checkin",
			filters={"employee": ("in", employees), "time": ("between", [day, add_days(day, 1)])},
			fields=["employee", "time"],
		)
		if getdate(row.time) == day
	}
	attendance = {
		row.employee: row.status
		for row in frappe.get_all(
			"Attendance",
			filters={"employee": ("in", employees), "attendance_date": day, "docstatus": 1},
			fields=["employee", "status"],
		)
	}
	holidays = _holiday_kinds([e for e in employees if e not in leave_kind], day)

	out: dict[str, str] = {}
	for employee in employees:
		status = attendance.get(employee)
		if employee in leave_kind:
			out[employee] = leave_kind[employee]
		elif status == "On Leave":
			out[employee] = "on_leave"
		elif employee in holidays:
			out[employee] = holidays[employee]
		elif employee in checkins or status in ("Present", "Work From Home", "Half Day"):
			out[employee] = "present"
		elif status == "Absent":
			out[employee] = "absent"
		else:
			out[employee] = "not_punched"
	return out


@connect_api(methods=["GET"])
def summary() -> dict:
	"""Team size, headcount per department and today's status counts."""
	members = team_of(frappe.session.user)
	day = getdate(nowdate())
	rows = (
		frappe.get_all("Employee", filters={"name": ("in", members)}, fields=["name", "department"])
		if members
		else []
	)
	by_department = Counter(row.department or "" for row in rows)
	statuses = Counter(today_status(members, day).values())
	return {
		"total": len(members),
		"by_department": [
			{"department": name, "count": count}
			for name, count in sorted(by_department.items(), key=lambda kv: (-kv[1], kv[0]))
		],
		"today": {
			"present": statuses["present"],
			"on_leave": statuses["on_leave"] + statuses["half_day_leave"],
			"absent": statuses["absent"],
			"not_punched": statuses["not_punched"],
			"off": sum(statuses[k] for k in OFF_STATUSES),
		},
	}


@connect_api(methods=["GET"])
def members(search: str = "", department: str = "", start: int = 0, page_length: int = 30) -> list[dict]:
	"""A page of the user's team, by employee name, optionally filtered by name/code and department."""
	team = team_of(frappe.session.user)
	if not team:
		return []
	filters: dict = {"name": ("in", team)}
	if department:
		filters["department"] = department
	or_filters = None
	if search:
		like = f"%{search}%"
		or_filters = {"employee_name": ("like", like), "name": ("like", like)}
	rows = frappe.get_all(
		"Employee",
		filters=filters,
		or_filters=or_filters,
		fields=["name", "employee_name", "designation", "department", "image"],
		order_by="employee_name asc, name asc",
		offset=cint(start),
		limit=cint(page_length),
	)
	statuses = today_status([row.name for row in rows], getdate(nowdate()))
	return [
		{
			"employee": row.name,
			"name": row.employee_name,
			"code": row.name,
			"designation": row.designation,
			"department": row.department,
			"image_url": community.image_url(row.name, row.image),
			"today_status": statuses[row.name],
		}
		for row in rows
	]
