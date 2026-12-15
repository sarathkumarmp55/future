"""My Team: who a user manages in Future Connect.

An employee is in a user's team when the user is their reporting manager, their leave approver, or
the HOD of their department (or of a department below it). HR Managers see everyone while
Future Connect Settings.team_hr_sees_all is on. Left employees and the user themself are never members.
"""

import frappe
from frappe import _

from future.mobile.connect.context import get_settings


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
