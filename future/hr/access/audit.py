"""Employee Access: a read-only capture of a site before HR turns the switch on (spec §13 call 8).

capture() reads, and never writes:
- the Custom DocPerm rows on the governed doctypes (role, level, if_owner and the rights it holds),
- the enabled users holding the Employee Self Service or Management role,
- the User Permission count per `allow` doctype,
- how many users are a leave approver of some employee, and how many employees head a department.
It returns names and counts only: no Employee field values, no salary data. System Manager only."""

import frappe

from future.hr.access.seed import governed_doctypes
from future.hr.access.settings import SETTINGS

AUDITED_ROLES = ("Employee Self Service", "Management")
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
	return {
		"employee_access_enabled": bool(frappe.db.get_single_value(SETTINGS, "employee_access_enabled")),
		"scope_active": bool(frappe.db.get_single_value(SETTINGS, "employee_access_scope_active")),
		"custom_docperms": _custom_docperms(),
		"role_holders": _role_holders(),
		"user_permissions": _user_permission_counts(),
		"leave_approvers": _distinct_count("Employee", "leave_approver"),
		"hods": _distinct_count("Department", "custom_hod"),
	}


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


def _role_holders() -> dict[str, dict]:
	"""{role: {count, users}}: the enabled users holding each audited role."""
	held = {}
	for role in AUDITED_ROLES:
		users = sorted(
			set(
				frappe.get_all(
					"Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent", distinct=True
				)
			)
			& set(frappe.get_all("User", filters={"enabled": 1}, pluck="name"))
		)
		held[role] = {"count": len(users), "users": users}
	return held


def _user_permission_counts() -> dict[str, int]:
	rows = frappe.get_all(
		"User Permission", fields=["allow", {"COUNT": "*", "as": "count"}], group_by="allow"
	)
	return {row.allow: row.count for row in rows}


def _distinct_count(doctype: str, field: str) -> int:
	if not frappe.get_meta(doctype).has_field(field):
		return 0
	return len(set(frappe.get_all(doctype, filters={field: ("is", "set")}, pluck=field)))
