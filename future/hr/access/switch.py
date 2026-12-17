"""Employee Access: Future HR Settings' "Switch to scope rules" and "Restore User Permissions" (design §6.6,
§13 calls 5 and 6), and new hires while the switch is on.

ERPNext gives every employee user an Employee and a Company User Permission (create_user_permission = 1).
They are ANDed with the permission hooks, so while the Employee one exists a restricted user stays own-only
(safe) and the team view cannot appear. "Switch to scope rules" removes the Employee one for restricted users
(the Company one stays: it narrows nothing the team view needs, ruling F-2), clears the tick so ERPNext does
not make them again, and seeds the role rights the rules rely on (seed.grant_access, ruling PF-1). It stores
what it changed in Future HR Settings' employee_access_scope_state: the switched users and grant_access's
undo record with the values it replaced. "Restore User Permissions" makes the Employee User Permission again
with ERPNext's helper for those users and the users the rules restrict now, and reverts exactly the stored
rights (ruling F-3), so Restore and then off is today's site. Neither ever runs on migrate.

Turning Employee Access off is refused while the switch is in effect (employee_access_scope_active): the
users have no self User Permissions then, so off without Restore would open more than today.

Notes: new hires made while the switch was on keep create_user_permission = 0 after it is turned off; Restore
ticks it again only for users the rules restrict or the switch touched, so other hires holding an
unrestricted role (HR) stay at 0. Restore's count looks for the user's own Employee User Permission row only.
A user holding one for an ancestor in the reports_to tree (Employee is a nested set) already covers their own
employee as a descendant, so add_user_permission skips it and the count can be one more than what is made."""

import json

import frappe
from frappe import _
from frappe.permissions import add_user_permission

from future.hr.access import audit, seed
from future.hr.access.settings import SETTINGS, access_settings, is_restricted

SWITCH_ROLES = ("HR Manager", "System Manager")
# while set, Salary Privacy lets the switch's own Custom DocPerm edits through (salary_privacy.on_validate)
SEEDING_FLAG = "employee_access_seeding"
# Future HR Settings: set by the switch, cleared by Restore; Employee Access cannot be turned off while set
SCOPE_FLAG = "employee_access_scope_active"
# Future HR Settings (hidden): {"granted": seed.grant_access's undo record, "users": [switched users]}
STATE_FIELD = "employee_access_scope_state"
# the User Permissions ERPNext's Employee.update_user_permissions makes (add_user_permission defaults)
ERPNEXT_SHAPE = {"is_default": 0, "apply_to_all_doctypes": 1, "hide_descendants": 0}
# the one the switch removes and Restore makes again (the Company one is left alone)
SELF_PERMISSION = "Employee"


def before_employee_insert(doc, method=None):
	"""Employee before_insert: once "Switch to scope rules" has run (and until Restore), ERPNext makes no self
	User Permissions for a new hire (they would hide the hire from their manager's team view). Before that,
	User Permissions are still the mechanism, so a hire keeps ERPNext's default."""
	if frappe.utils.cint(frappe.db.get_single_value(SETTINGS, SCOPE_FLAG)):
		doc.create_user_permission = 0


@frappe.whitelist(methods=["POST"])
def switch_to_scope(dry_run: int = 1) -> dict:
	"""Remove restricted users' Employee User Permissions, untick create_user_permission on their Employees,
	seed the role rights and store what changed. dry_run=1 only counts, and lists the Employee-linked
	doctypes the rules do not govern. Returns {"users": n, "user_permissions": m}."""
	_check_caller()
	if not access_settings().enabled:
		frappe.throw(_("Turn on Employee Access before switching to the scope rules."))
	employees = [emp for emp in _employees() if emp.create_user_permission or emp.self_perms]
	counts = _counts(employees, "self_perms")
	if frappe.utils.cint(dry_run):
		return {**counts, "ungoverned_employee_doctypes": audit.ungoverned_employee_doctypes()}
	for emp in employees:
		for name in emp.self_perms.values():
			frappe.delete_doc("User Permission", name, force=True, ignore_permissions=True)
		# no save: Employee.on_update would run ERPNext's update_user_permissions again
		frappe.db.set_value("Employee", emp.name, "create_user_permission", 0, update_modified=False)
	granted = _as_seeding(seed.grant_access)
	_store_state(granted.undo, {emp.user_id for emp in employees})
	# Employee Access cannot be turned off until Restore (FutureHRSettings.validate_access_switch_off)
	frappe.db.set_single_value(SETTINGS, SCOPE_FLAG, 1)
	_record(
		_("Switch to scope rules"),
		counts,
		_("User Permissions removed"),
		[
			_("Role rights: {0}").format(", ".join(granted.docperms) or _("none changed")),
			_("Report roles: {0}").format(", ".join(granted.report_roles) or _("none changed")),
			_("Share removed on: {0}").format(", ".join(granted.share_revoked) or _("none")),
		],
	)
	return counts


@frappe.whitelist(methods=["POST"])
def restore(dry_run: int = 1) -> dict:
	"""Tick create_user_permission again and make the Employee User Permission with ERPNext's helper for the
	users the switch touched and the users the rules restrict, revert the rights the switch seeded, and clear
	the stored state and the flag. Works with the switch on or off (it is the way back). dry_run=1 only
	counts. Returns {"users": n, "user_permissions": m}."""
	_check_caller()
	state = _state()
	employees = [
		emp for emp in _employees(state.get("users")) if not emp.create_user_permission or emp.missing
	]
	counts = _counts(employees, "missing")
	if frappe.utils.cint(dry_run):
		return counts
	for emp in employees:
		frappe.db.set_value("Employee", emp.name, "create_user_permission", 1, update_modified=False)
		# the call Employee.update_user_permissions makes; it skips one that exists
		add_user_permission(SELF_PERMISSION, emp.name, emp.user_id, ignore_permissions=True)
	reverted = _as_seeding(seed.revert_access, state.get("granted"))
	# always, even with nothing to make: the flag must never stay stuck on
	frappe.db.set_single_value(SETTINGS, STATE_FIELD, None)
	frappe.db.set_single_value(SETTINGS, SCOPE_FLAG, 0)
	_record(
		_("Restore User Permissions"),
		counts,
		_("User Permissions made"),
		[_("Rights the switch seeded, reverted: {0}").format(", ".join(reverted) or _("none"))],
	)
	return counts


def _state() -> dict:
	"""The stored state, read from the database (the field is never trusted from a form)."""
	value = frappe.db.get_single_value(SETTINGS, STATE_FIELD)
	state = frappe.parse_json(value) if value else None
	return state if isinstance(state, dict) else {}


def _store_state(undo: dict, users: set[str]) -> None:
	"""Add this run's undo records and users to the stored state (a second run before Restore adds to the
	first one's)."""
	state = _state()
	granted = state.get("granted") or {}
	for key, items in undo.items():
		granted[key] = [*(granted.get(key) or []), *items]
	state["granted"] = granted
	state["users"] = sorted(set(state.get("users") or []) | users)
	frappe.db.set_single_value(SETTINGS, STATE_FIELD, json.dumps(state, sort_keys=True))


def _check_caller() -> None:
	frappe.only_for(SWITCH_ROLES)


def _employees(extra_users=None) -> list[frappe._dict]:
	"""The Employees of the users the rules restrict (and of extra_users) with their Employee User
	Permission: self_perms {(allow, value): name} and missing [(allow, value)]."""
	rows = frappe.get_all(
		"Employee",
		filters={"user_id": ("is", "set")},
		fields=["name", "user_id", "company", "create_user_permission"],
		order_by="name",
	)
	users = {row.user_id for row in rows}
	selected = {user for user in users if is_restricted(user, ignore_switch=True)}
	selected |= users & set(extra_users or ())
	perms = {}
	for perm in frappe.get_all(
		"User Permission",
		filters={"user": ("in", selected or [""]), "allow": SELF_PERMISSION, **ERPNEXT_SHAPE},
		fields=["name", "user", "allow", "for_value", "applicable_for"],
	):
		if not perm.applicable_for:
			perms[(perm.user, perm.allow, perm.for_value)] = perm.name
	employees = []
	for row in rows:
		if row.user_id not in selected:
			continue
		key = (SELF_PERMISSION, row.name)
		row.self_perms = {key: perms[(row.user_id, *key)]} if (row.user_id, *key) in perms else {}
		row.missing = [] if row.self_perms else [key]
		employees.append(row)
	return employees


def _counts(employees: list[frappe._dict], field: str) -> dict:
	"""Users touched and distinct User Permissions (a user's employees may share a company)."""
	perms = {(emp.user_id, *key) for emp in employees for key in emp[field]}
	return {"users": len({emp.user_id for emp in employees}), "user_permissions": len(perms)}


def _as_seeding(call, *args):
	"""seed.grant_access / revert_access as a system action: the caller is HR Manager / System Manager
	(checked here too), and Salary Privacy lets these Custom DocPerm edits through without a custodian
	(ruling T3-c)."""
	frappe.only_for(SWITCH_ROLES)
	previous = frappe.flags.get(SEEDING_FLAG)
	frappe.flags[SEEDING_FLAG] = True
	try:
		return call(*args)
	finally:
		frappe.flags[SEEDING_FLAG] = previous


def _record(action: str, counts: dict, perms_label: str, lines: list[str]) -> None:
	body = [
		_("{0} by {1}").format(action, frappe.session.user),
		_("Users: {0}").format(counts["users"]),
		f"{perms_label}: {counts['user_permissions']}",
		*lines,
	]
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": SETTINGS,
			"reference_name": SETTINGS,
			"content": "<br>".join(frappe.utils.escape_html(line) for line in body),
		}
	).insert(ignore_permissions=True)
