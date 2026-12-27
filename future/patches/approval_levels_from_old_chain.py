"""Approval Level 1-4 replace HR Admin (level 1) and Team Lead (level 2) on Employee.

The old fields named a User; the new ones name an Employee (whose login decides). Each value moves to the
Employee of that user (level 1 / level 2) when there is exactly one; the rest are logged. Then the two old
Custom Fields are deleted. Nothing to move on erp.edfuture.in (no values set)."""

import frappe

OLD = (("custom_hr_admin", "custom_approval_level_1"), ("custom_team_lead", "custom_approval_level_2"))


def execute():
	if not frappe.db.table_exists("Employee"):
		return
	from future.mobile.connect.fields import ensure_connect_fields

	ensure_connect_fields()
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
