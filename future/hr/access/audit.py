"""Employee Access: a read-only capture of a site before HR turns the switch on (spec §13 call 8).

capture() reads, and never writes:
- the Custom DocPerm rows on the governed doctypes (role, level, if_owner and the rights it holds),
- the enabled users holding the Employee Self Service or Management role,
- the User Permission count per `allow` doctype,
- how many users are a leave approver of some employee, and how many employees head a department,
- Employee's search fields and title field (the Desk picker shows only ID and name when they are narrow),
- whether Salary Privacy is on, how many companies there are, who holds Report Manager,
- the Custom Roles of the listed reports (the switch edits or makes them),
- the Employee-linked doctypes the rules do not govern that restricted users can read
  (ungoverned_employee_doctypes, also listed by the switch's dry run),
- the users the rules would restrict who hold an Accounts, Projects or Leave Approver role.
It returns names and counts only: no Employee field values, no salary data. System Manager only."""

from collections import defaultdict

import frappe

from future.hr.access.permissions import ALWAYS_ELSEWHERE, _target
from future.hr.access.seed import governed_doctypes
from future.hr.access.settings import NEVER_RESTRICTED, SETTINGS, access_settings
from future.hr.hod import hod_employees

AUDITED_ROLES = ("Employee Self Service", "Management")
# roles whose holders HR may expect to keep their reach once restricted (settings review before go-live)
RESTRICTED_ROLES_AUDITED = (
	"Accounts User",
	"Accounts Manager",
	"Projects User",
	"Projects Manager",
	"Leave Approver",
)
# every signed-in user has them (frappe.get_roles)
AUTOMATIC_ROLES = ("All", "Guest")
RIGHTS = (
	"read",
	"write",
	"create",
	"submit",
	"cancel",
	"amend",
	"delete",
	"report",
	"export",
	"import",
	"print",
	"email",
	"share",
	"select",
)


@frappe.whitelist(methods=["GET"])
def capture() -> dict:
	"""The read-only summary above."""
	frappe.only_for("System Manager")
	employee = frappe.get_meta("Employee")
	restricted = restricted_user_roles()
	return {
		"employee_access_enabled": bool(frappe.db.get_single_value(SETTINGS, "employee_access_enabled")),
		"scope_active": bool(frappe.db.get_single_value(SETTINGS, "employee_access_scope_active")),
		"custom_docperms": _custom_docperms(),
		"role_holders": {role: _holders(_users_with(role)) for role in AUDITED_ROLES},
		"user_permissions": _user_permission_counts(),
		"leave_approvers": _distinct_count("Employee", "leave_approver"),
		"hods": len(hod_employees()),
		"employee_search": {
			"search_fields": employee.search_fields or "",
			"title_field": employee.title_field or "",
		},
		"salary_privacy_enabled": bool(
			frappe.db.exists("DocType", "Salary Privacy Settings")
			and frappe.db.get_single_value("Salary Privacy Settings", "enabled")
		),
		"company_count": frappe.db.count("Company"),
		"report_manager_holders": _holders(_users_with("Report Manager")),
		"report_custom_roles": _report_custom_roles(),
		"ungoverned_employee_doctypes": ungoverned_employee_doctypes(restricted),
		"restricted_role_holders": {
			role: _holders(user for user, roles in restricted.items() if role in roles)
			for role in RESTRICTED_ROLES_AUDITED
		},
	}


def restricted_user_roles() -> dict[str, set[str]]:
	"""{user: roles} of the enabled users the rules would restrict with the switch on (settings.is_restricted
	with ignore_switch), from the Has Role table in one read."""
	unrestricted = access_settings().unrestricted_roles
	enabled = set(frappe.get_all("User", filters={"enabled": 1}, pluck="name")) - set(NEVER_RESTRICTED)
	held = defaultdict(set)
	for row in frappe.get_all("Has Role", filters={"parenttype": "User"}, fields=["parent", "role"]):
		if row.parent in enabled:
			held[row.parent].add(row.role)
	return {user: roles | set(AUTOMATIC_ROLES) for user, roles in held.items() if not roles & unrestricted}


def ungoverned_employee_doctypes(restricted: dict[str, set[str]] | None = None) -> list[dict]:
	"""[{doctype, fields, roles}]: doctypes with a Link to Employee that the permission hooks do not govern
	(permissions._target) and that no module hook of this app governs either, readable (level 0) by a role some
	restricted user holds: restricted users see every row of them. Employee itself, child tables and
	singles are left out."""
	if restricted is None:
		restricted = restricted_user_roles()
	held = set().union(*restricted.values()) if restricted else set()
	if not held:
		return []
	links = defaultdict(set)
	for table, parent in (("DocField", "parent"), ("Custom Field", "dt")):
		for row in frappe.get_all(
			table, filters={"fieldtype": "Link", "options": "Employee"}, fields=[parent, "fieldname"]
		):
			links[row[parent]].add(row.fieldname)
	# this app's own doctype hooks (e.g. Employee Profile Request: the employee's own requests and HR)
	own_hooks = set(frappe.get_hooks("permission_query_conditions", app_name="future")) - {"*"}
	found = []
	for doctype in sorted(links):
		if doctype == "Employee" or doctype in ALWAYS_ELSEWHERE | own_hooks:
			continue
		if not frappe.db.exists("DocType", doctype):
			continue
		meta = frappe.get_meta(doctype)
		rule = access_settings().rules.get(doctype)
		if meta.istable or meta.issingle or (rule and rule.handled_elsewhere) or _target(doctype):
			continue
		readers = _readers(doctype) & held
		if readers:
			found.append({"doctype": doctype, "fields": sorted(links[doctype]), "roles": sorted(readers)})
	return found


def _readers(doctype: str) -> set[str]:
	"""Roles with level-0 read on the doctype (its Custom DocPerms when it has any, as frappe reads them)."""
	table = "Custom DocPerm" if frappe.db.exists("Custom DocPerm", {"parent": doctype}) else "DocPerm"
	return set(frappe.get_all(table, filters={"parent": doctype, "permlevel": 0, "read": 1}, pluck="role"))


def _users_with(role: str) -> set[str]:
	return set(
		frappe.get_all(
			"Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent", distinct=True
		)
	) & set(frappe.get_all("User", filters={"enabled": 1}, pluck="name"))


def _holders(users) -> dict:
	users = sorted(set(users))
	return {"count": len(users), "users": users}


def _report_custom_roles() -> dict[str, list[str] | None]:
	"""{report: the roles of its Custom Role, or None when it has none} for the listed reports."""
	found = {}
	for report in access_settings().reports:
		if not frappe.db.exists("Report", report):
			continue
		custom = frappe.db.get_value("Custom Role", {"report": report})
		found[report] = (
			sorted(
				frappe.get_all(
					"Has Role", filters={"parent": custom, "parenttype": "Custom Role"}, pluck="role"
				)
			)
			if custom
			else None
		)
	return found


def _custom_docperms() -> dict[str, list[dict]]:
	"""{doctype: [{role, permlevel, if_owner, rights}]} for each governed doctype (an empty list: the
	doctype runs on its standard DocPerms)."""
	captured = {}
	for doctype in governed_doctypes():
		rows = frappe.get_all(
			"Custom DocPerm",
			filters={"parent": doctype},
			fields=["role", "permlevel", "if_owner", *RIGHTS],
			order_by="role asc, permlevel asc",
		)
		captured[doctype] = [
			{
				"role": row.role,
				"permlevel": row.permlevel,
				"if_owner": row.if_owner,
				"rights": [right for right in RIGHTS if row.get(right)],
			}
			for row in rows
		]
	return captured


def _user_permission_counts() -> dict[str, int]:
	rows = frappe.get_all(
		"User Permission", fields=["allow", {"COUNT": "*", "as": "count"}], group_by="allow"
	)
	return {row.allow: row.count for row in rows}


def _distinct_count(doctype: str, field: str) -> int:
	if not frappe.get_meta(doctype).has_field(field):
		return 0
	return len(set(frappe.get_all(doctype, filters={field: ("is", "set")}, pluck=field)))
