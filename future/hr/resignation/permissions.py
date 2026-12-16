"""Who may see a Resignation: HR and System Managers all; everyone else only their own, or the
ones assigned to them as reporting manager or HOD."""

import json

import frappe
from frappe.utils import cint

PRIVATE_VERSION_DOCTYPES = ("Resignation", "Tenure Review")
UNRESTRICTED = ("HR Manager", "HR User", "System Manager")


def _unrestricted(user: str) -> bool:
	return user == "Administrator" or bool(set(frappe.get_roles(user)) & set(UNRESTRICTED))


def query_conditions(user: str | None = None) -> str:
	user = user or frappe.session.user
	if _unrestricted(user):
		return ""
	quoted = frappe.db.escape(user)
	return (
		f"(`tabResignation`.`employee` in (select `name` from `tabEmployee` where `user_id` = {quoted})"
		f" or `tabResignation`.`rm_user` = {quoted} or `tabResignation`.`hod_user` = {quoted})"
	)


def has_permission(doc, ptype: str | None = None, user: str | None = None, **kwargs) -> bool:
	"""Can only restrict: False denies, True leaves the role rules to decide."""
	user = user or frappe.session.user
	if _unrestricted(user):
		return True
	name = doc.get("name")
	if not name or not frappe.db.exists("Resignation", name):
		return True
	# read from the database: the doc handed in may have its permlevel fields stripped
	row = frappe.db.get_value("Resignation", name, ["employee", "rm_user", "hod_user"], as_dict=True)
	own = frappe.db.get_value("Employee", row.employee, "user_id")
	return user in (own, row.rm_user, row.hod_user)


def strip_private_changes(doc, method=None) -> None:
	"""Doc event of Version (before_insert): the Version of a Resignation or Tenure Review is read by
	everyone who can read the document (the form's timeline, get_docinfo), so it never records a
	permlevel 1+ field (the reporting manager's and HOD's recommendation and remark). Read from the
	meta: a new such field is covered too. status is permlevel 0 and stays: the app's stages read it from the Versions."""
	if doc.ref_doctype not in PRIVATE_VERSION_DOCTYPES or not doc.data:
		return
	try:
		data = json.loads(doc.data)
	except ValueError:
		return
	meta = frappe.get_meta(doc.ref_doctype)
	private = {f.fieldname for f in meta.fields if cint(f.permlevel) >= 1}
	private_tables = {f.fieldname for f in meta.get_table_fields() if f.fieldname in private}
	if data.get("changed"):
		data["changed"] = [c for c in data["changed"] if c and c[0] not in private]
	for key in ("added", "removed", "row_changed"):
		if data.get(key):
			data[key] = [r for r in data[key] if r and r[0] not in private_tables]
	if data.get("row_changed"):
		for row in data["row_changed"]:
			if len(row) > 3 and isinstance(row[3], list):
				child = frappe.get_meta(meta.get_field(row[0]).options)
				hidden = {f.fieldname for f in child.fields if cint(f.permlevel) >= 1}
				row[3] = [c for c in row[3] if c and c[0] not in hidden]
	doc.data = frappe.as_json(data, indent=None, separators=(",", ":"))
