"""Approval Level 1-4 replace HR Admin (level 1) and Team Lead (level 2) on Employee.

The old fields named a User; the new ones name an Employee (whose login decides). Each value moves to the
Employee of that user (level 1 / level 2) when there is exactly one; the rest are logged. Then the two old
Custom Fields are deleted. Nothing to move on erp.edfuture.in (no values set).

The Future HR Settings field lists (profile request blocklist, self-edit fields) are cleaned too: a name
Employee no longer has makes every save of the settings fail. In the blocklist the old fields give way to
HOD and Level 1-4 (still blocked from self-service requests); in the self-edit list they are dropped."""

import frappe

OLD = (("custom_hr_admin", "custom_approval_level_1"), ("custom_team_lead", "custom_approval_level_2"))
SETTINGS = "Future HR Settings"
NEW_BLOCKED = (
	"custom_hod",
	"custom_approval_level_1",
	"custom_approval_level_2",
	"custom_approval_level_3",
	"custom_approval_level_4",
)


def execute():
	if not frappe.db.table_exists("Employee"):
		return
	from future.mobile.connect.fields import ensure_connect_fields

	ensure_connect_fields()
	fix_settings_lists()
	columns = set(frappe.db.get_table_columns("Employee"))
	for old, new in OLD:
		if old not in columns:
			continue
		rows = frappe.db.sql(
			f"select name, `{old}` as user from `tabEmployee` where ifnull(`{old}`, '') != ''", as_dict=True
		)
		for row in rows:
			holders = frappe.get_all("Employee", filters={"user_id": row.user}, pluck="name")
			if len(holders) == 1 and holders[0] != row.name:
				frappe.db.set_value("Employee", row.name, new, holders[0], update_modified=False)
			else:
				frappe.log_error(
					title="Approval levels: could not move an old chain value",
					message=f"Employee {row.name}: {old} = {row.user} ({len(holders)} employees with that login)",
				)
		name = f"Employee-{old}"
		if frappe.db.exists("Custom Field", name):
			frappe.delete_doc("Custom Field", name, ignore_permissions=True, force=True)


def fix_settings_lists():
	"""Take the old fields out of the stored Future HR Settings lists (written directly: saving the
	settings would fail on the very names being removed)."""
	if not frappe.db.exists("DocType", SETTINGS):
		return
	old = {name for name, _new in OLD}
	for fieldname, replacement in (
		("profile_request_blocklist", NEW_BLOCKED),
		("employee_self_edit_fields", ()),
	):
		value = frappe.db.get_single_value(SETTINGS, fieldname)
		lines = [line.strip().lower() for line in (value or "").splitlines() if line.strip()]
		if not old.intersection(lines):
			continue
		out = []
		for line in lines:
			out.extend(replacement if line in old else (line,))
		frappe.db.set_single_value(SETTINGS, fieldname, "\n".join(dict.fromkeys(out)))
