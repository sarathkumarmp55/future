"""Employee Access: the role rights the rules rely on (ruling PF-1). Called only by Future HR Settings'
"Switch to scope rules" (Task 4) while the switch is on, never on migrate.

grant_access() gives the Employee role
- write on Employee (the permission hooks keep it to the user's own record and allowed fields),
- report on Salary Slip and Leave Ledger Entry (CTC Break-up, Income Tax Computation and Leave Ledger
  check it; Report Builder stays narrowed by the payslip hooks / own-only),
- the listed, not refused reports (a Custom Role holding the report's own roles plus Employee),
and revoke_share() takes `share` away from the Employee and Employee Self Service roles on the
governed doctypes. grant_access() also returns `undo`: each row or Custom Role it made or changed, with the
values it replaced, which revert_access() puts back (ruling F-3: Restore User Permissions).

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
	changes = frappe._dict(
		docperms=[], report_roles=[], share_revoked=[], undo={"docperms": [], "report_roles": [], "share": []}
	)
	for doctype, right in ROLE_RIGHTS:
		if undo := _grant_right(doctype, right):
			changes.docperms.append(f"{doctype}: {right}")
			changes.undo["docperms"].append(undo)
	for undo in _grant_report_roles():
		changes.report_roles.append(undo["report"])
		changes.undo["report_roles"].append(undo)
	for undo in _revoke_share():
		changes.share_revoked.append(undo["doctype"])
		changes.undo["share"].append(undo)
	return changes


def _grant_right(doctype: str, right: str) -> dict | None:
	"""Read + the right on the Employee role's level-0 row (added when the doctype has none for the role).
	Returns the undo record {doctype, row, inserted, previous}, or None when nothing changed."""
	if not frappe.db.exists("DocType", doctype):
		return None
	setup_custom_perms(doctype)
	filters = {"parent": doctype, "role": ROLE, "permlevel": 0, "if_owner": 0}
	inserted = not frappe.db.exists("Custom DocPerm", filters)
	if inserted:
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
		return None
	update_custom_docperm(row.name, {"read": 1, right: 1})
	validate_permissions_for_doctype(doctype)
	return {
		"doctype": doctype,
		"row": row.name,
		"inserted": inserted,
		"previous": {"read": row.read or 0, right: row.get(right) or 0},
	}


def grant_report_roles() -> list[str]:
	"""Let the Employee role open the listed, not refused reports. Returns the reports changed."""
	return [undo["report"] for undo in _grant_report_roles()]


def _grant_report_roles() -> list[dict]:
	return [
		undo
		for report, rule in access_settings().reports.items()
		if not rule.refused and frappe.db.exists("Report", report) and (undo := _grant_report_role(report))
	]


def _grant_report_role(report: str) -> dict | None:
	"""The undo record {report, custom_role, created}, or None when nothing changed."""
	custom = frappe.db.get_value("Custom Role", {"report": report})
	if custom:
		doc = frappe.get_doc("Custom Role", custom)
		if ROLE in {row.role for row in doc.roles}:
			return None
		doc.append("roles", {"role": ROLE})
		doc.save(ignore_permissions=True)
		return {"report": report, "custom_role": doc.name, "created": False}
	roles = frappe.get_all("Has Role", filters={"parent": report, "parenttype": "Report"}, pluck="role")
	if not roles or ROLE in roles:
		return None  # open to every role, or already the Employee role's
	# a Custom Role replaces the report's roles (Report.is_permitted), so it keeps them
	doc = frappe.get_doc(
		{"doctype": "Custom Role", "report": report, "roles": [{"role": role} for role in [*roles, ROLE]]}
	).insert(ignore_permissions=True)
	return {"report": report, "custom_role": doc.name, "created": True}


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
	return [undo["doctype"] for undo in _revoke_share()]


def _revoke_share() -> list[dict]:
	"""revoke_share's undo records {doctype, rows}: the Custom DocPerm rows whose share was 1."""
	revoked = []
	for doctype in governed_doctypes():
		custom = frappe.db.exists("Custom DocPerm", {"parent": doctype})
		if not _role_rows(doctype, "Custom DocPerm" if custom else "DocPerm"):
			continue
		setup_custom_perms(doctype)
		rows = [row.name for row in _role_rows(doctype, "Custom DocPerm")]
		for name in rows:
			update_custom_docperm(name, {"share": 0})
		validate_permissions_for_doctype(doctype)
		revoked.append({"doctype": doctype, "rows": rows})
	return revoked


def revert_access(undo: dict) -> list[str]:
	"""Put back what grant_access changed, from its `undo` record (latest change first): share on the rows
	it took it from, the previous rights on the rows it edited, the rows it added deleted, and the Employee
	role taken off the Custom Roles it edited or the Custom Roles it made deleted. A row or Custom Role
	removed since is skipped. The standard rows setup_custom_perms copied stay: they hold the same rights.
	Returns what was reverted, for the record."""
	undo = undo or {}
	done = []
	for item in reversed(undo.get("share") or []):
		rows = [name for name in item["rows"] if frappe.db.exists("Custom DocPerm", name)]
		for name in rows:
			update_custom_docperm(name, {"share": 1})
		if rows:
			validate_permissions_for_doctype(item["doctype"])
			done.append(_("{0}: share").format(item["doctype"]))
	for item in reversed(undo.get("docperms") or []):
		if not frappe.db.exists("Custom DocPerm", item["row"]):
			continue
		if item["inserted"]:
			frappe.delete_doc("Custom DocPerm", item["row"], ignore_permissions=True, force=True)
			frappe.clear_cache(doctype=item["doctype"])
		else:
			update_custom_docperm(item["row"], item["previous"])
			validate_permissions_for_doctype(item["doctype"])
		done.append(item["doctype"])
	for item in reversed(undo.get("report_roles") or []):
		if not frappe.db.exists("Custom Role", item["custom_role"]):
			continue
		if item["created"]:
			frappe.delete_doc("Custom Role", item["custom_role"], ignore_permissions=True, force=True)
		else:
			doc = frappe.get_doc("Custom Role", item["custom_role"])
			doc.set("roles", [row for row in doc.roles if row.role != ROLE])
			doc.save(ignore_permissions=True)
		done.append(item["report"])
	return done
