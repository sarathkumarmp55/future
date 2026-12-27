"""Whose HR records a user may see: their own employees, and their team.

The team is the one rule shared with Future Connect's My Team (future.mobile.connect.team.team_of):
the employees the user is reporting manager of (reports_to), leave approver of (leave_approver = user),
or HOD of (Employee custom_hod; or Department custom_hod, with every department below it by lft/rgt). Here the team keeps
every status (history stays visible) and never includes the user's own employees; Connect narrows the
same rule to Active employees. Results are cached for the request on frappe.local."""

import frappe

from future.hr import hod as hod_lookup
from future.hr.access.settings import SCOPE_CACHE_KEY


def request_cache() -> dict:
	"""This request's scope cache on frappe.local (settings.clear_cache() empties it)."""
	cache = getattr(frappe.local, SCOPE_CACHE_KEY, None)
	if cache is None:
		cache = {}
		setattr(frappe.local, SCOPE_CACHE_KEY, cache)
	return cache


def team_members(user: str, own: list[str], filters: dict | None = None) -> set[str]:
	"""Employees the user manages as reporting manager, leave approver or HOD (department subtree),
	narrowed by filters (e.g. status). own: the user's own employees; exclude them through filters."""
	base = dict(filters or {})
	members: set[str] = set()
	if own:
		members.update(frappe.get_all("Employee", filters={**base, "reports_to": ("in", own)}, pluck="name"))
	members.update(frappe.get_all("Employee", filters={**base, "leave_approver": user}, pluck="name"))
	if own:
		bounds = frappe.get_all("Department", filters={"custom_hod": ("in", own)}, fields=["lft", "rgt"])
		for bound in bounds:
			departments = frappe.get_all(
				"Department", filters={"lft": (">=", bound.lft), "rgt": ("<=", bound.rgt)}, pluck="name"
			)
			members.update(
				frappe.get_all("Employee", filters={**base, "department": ("in", departments)}, pluck="name")
			)
		members.update(hod_lookup.members(own, base))
	return members


def own_employees(user: str) -> list[str]:
	"""The user's Employee records (user_id = user), any status."""
	key = ("own", user)
	cache = request_cache()
	if key not in cache:
		cache[key] = frappe.get_all("Employee", filters={"user_id": user}, pluck="name", order_by="name")
	return cache[key]


def team_employees(user: str) -> list[str]:
	"""The user's team, any status, own employees excluded."""
	key = ("team", user)
	cache = request_cache()
	if key not in cache:
		own = own_employees(user)
		filters = {"name": ("not in", own)} if own else {}
		cache[key] = sorted(team_members(user, own, filters))
	return cache[key]


def in_scope(user: str, employee: str | None, team: bool) -> bool:
	"""Whether the employee is the user's own, or (team=True) in the user's team."""
	if not employee:
		return False
	if employee in own_employees(user):
		return True
	return bool(team) and employee in team_employees(user)
