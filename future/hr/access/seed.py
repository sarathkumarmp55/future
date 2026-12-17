"""Employee Access: the role rights the rules rely on (ruling PF-1). Called only by Future HR Settings'
"Switch to scope rules" (Task 4) while the switch is on, never on migrate.

grant_access() gives the Employee role
- write on Employee (the permission hooks keep it to the user's own record and allowed fields),
- report on Salary Slip and Leave Ledger Entry (CTC Break-up, Income Tax Computation and Leave Ledger
  check it; Report Builder stays narrowed by the payslip hooks / own-only),
- the listed, not refused reports (a Custom Role holding the report's own roles plus Employee),
and revoke_share() takes `share` away from the Employee and Employee Self Service roles on the
governed doctypes.

Frappe ignores a doctype's standard DocPerms once it has any Custom DocPerm, so rows are edited in place
(Role Permission Manager style: the standard rows are copied first when the doctype has none)."""

import frappe
from frappe import _
from frappe.core.doctype.custom_docperm.custom_docperm import update_custom_docperm
from frappe.core.doctype.doctype.doctype import validate_permissions_for_doctype
from frappe.permissions import setup_custom_perms

from future.hr.access.permissions import HRMS, _target
from future.hr.access.settings import DERIVED_EMPLOYEE_DOCTYPE, access_settings

ROLE = "Employee"
# (doctype, right) the Employee role needs once the rules apply
ROLE_RIGHTS = (("Employee", "write"), ("Salary Slip", "report"), ("Leave Ledger Entry", "report"))


def grant_access() -> frappe._dict:
	"""Seed the rights above; idempotent. Returns what changed. Refused while the switch is off."""
	if not access_settings().enabled:
		frappe.throw(_("Turn on Employee Access before granting its rights."))
	changes = frappe._dict(docperms=[], report_roles=[], share_revoked=[])
	for doctype, right in ROLE_RIGHTS:
		if _grant_right(doctype, right):
			changes.docperms.append(f"{doctype}: {right}")
	changes.report_roles = grant_report_roles()
	changes.share_revoked = revoke_share()
	return changes


def _grant_right(doctype: str, right: str) -> bool:
	"""Read + the right on the Employee role's level-0 row (added when the doctype has none for the role)."""
	if not frappe.db.exists("DocType", doctype):
		return False
	setup_custom_perms(doctype)
	filters = {"parent": doctype, "role": ROLE, "permlevel": 0, "if_owner": 0}
	if not frappe.db.exists("Custom DocPerm", filters):
		# not add_permission: its save() needs Custom DocPerm rights an HR Manager does not have
		frappe.get_doc(
			{
				"doctype": "Custom DocPerm",
				"parent": doctype,
				"parenttype": "DocType",
				"parentfield": "permissions",
				**filters,
			}
		).insert(ignore_permissions=True)
	row = frappe.db.get_value("Custom DocPerm", filters, ["name", "read", right], as_dict=True)
	if row.read and row.get(right):
		return False
	update_custom_docperm(row.name, {"read": 1, right: 1})
	validate_permissions_for_doctype(doctype)
	return True


def grant_report_roles() -> list[str]:
	"""Let the Employee role open the listed, not refused reports. Returns the reports changed."""
	granted = []
	for report, rule in access_settings().reports.items():
		if rule.refused or not frappe.db.exists("Report", report):
			continue
		if _grant_report_role(report):
			granted.append(report)
	return granted


def _grant_report_role(report: str) -> bool:
	custom = frappe.db.get_value("Custom Role", {"report": report})
	if custom:
		doc = frappe.get_doc("Custom Role", custom)
		if ROLE in {row.role for row in doc.roles}:
			return False
		doc.append("roles", {"role": ROLE})
		doc.save(ignore_permissions=True)
		return True
	roles = frappe.get_all("Has Role", filters={"parent": report, "parenttype": "Report"}, pluck="role")
	if not roles or ROLE in roles:
		return False  # open to every role, or already the Employee role's
	# a Custom Role replaces the report's roles (Report.is_permitted), so it keeps them
	frappe.get_doc(
		{"doctype": "Custom Role", "report": report, "roles": [{"role": role} for role in [*roles, ROLE]]}
	).insert(ignore_permissions=True)
	return True


def governed_doctypes() -> list[str]:
	"""The doctypes the permission hooks narrow (permissions._target): rule rows, Employee, Holiday List and
	the HRMS app's doctypes with an Employee link."""
	modules = frappe.get_all("Module Def", filters={"app_name": HRMS}, pluck="name")
	candidates = set(access_settings().rules) | {"Employee", DERIVED_EMPLOYEE_DOCTYPE}
	candidates |= set(
		frappe.get_all(
			"DocType", filters={"module": ("in", modules), "istable": 0, "issingle": 0}, pluck="name"
		)
	)
	return sorted(dt for dt in candidates if frappe.db.exists("DocType", dt) and _target(dt))


# the employee roles that lose `share` on governed doctypes
SHARE_ROLES = (ROLE, "Employee Self Service")


def _role_rows(doctype: str, docperm: str) -> list[frappe._dict]:
	return frappe.get_all(
		docperm, filters={"parent": doctype, "role": ("in", SHARE_ROLES), "share": 1}, fields=["name"]
	)


def revoke_share() -> list[str]:
	"""Take `share` from the Employee and Employee Self Service roles on the governed doctypes where they
	have it. Returns the doctypes."""
	revoked = []
	for doctype in governed_doctypes():
		custom = frappe.db.exists("Custom DocPerm", {"parent": doctype})
		if not _role_rows(doctype, "Custom DocPerm" if custom else "DocPerm"):
			continue
		setup_custom_perms(doctype)
		for row in _role_rows(doctype, "Custom DocPerm"):
			update_custom_docperm(row.name, {"share": 0})
		validate_permissions_for_doctype(doctype)
		revoked.append(doctype)
	return revoked
