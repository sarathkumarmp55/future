"""Employee ID from the employee's Group (custom_payroll_group): prefix + running number.

The prefix and digits per Group live in Future HR Settings > Employee ID by Group (e.g. Staff → FTR,
5 digits → FTR00376). The next ID is always the highest existing ID with that prefix + 1: a deleted
last ID (FTR00015 when 14 is the highest left) is used again, an older gap never is. A Group without
a row keeps HR Settings' naming; data imported with its own ID keeps that ID (autoname does not run).

The form shows the next ID before saving (preview_employee_id). A Group changed on a saved employee
goes through change_group, which renames the employee to the new Group's next ID (links follow) and
keeps the old ID in Old Employee Code when that is blank; a plain save that changes the Group of an
employee whose ID belongs to another prefix is refused (validate)."""

import frappe
from frappe import _
from frappe.model.naming import getseries

DEFAULT_SERIES = (
	("Staff", "FTR", 5),
	("Consultant", "CST", 5),
	("Apprentice", "TRN", 5),
)


def series_by_group():
	rows = frappe.get_all(
		"Employee ID Series",
		filters={
			"parenttype": "Future HR Settings",
			"parentfield": "employee_id_series",
		},
		fields=["payroll_group", "prefix", "digits"],
	)
	return {row.payroll_group: row for row in rows}


def _id_pattern(prefix, digits=None):
	count = f"{{{digits}}}" if digits else "+"
	return f"^{prefix}[0-9]{count}$"


def highest_number(prefix, digits):
	"""Highest number used by an Employee ID of exactly prefix + `digits` digits."""
	return (
		frappe.db.sql(
			"""select max(cast(substring(name, %(start)s) as unsigned)) from `tabEmployee`
			where name like %(like)s and name regexp %(pattern)s""",
			{
				"start": len(prefix) + 1,
				"like": f"{prefix}%",
				"pattern": _id_pattern(prefix, digits),
			},
		)[0][0]
		or 0
	)


def next_employee_id(prefix, digits):
	getseries(prefix, digits)  # creates and locks the counter row
	frappe.db.sql(
		"update `tabSeries` set current = %s where name = %s",
		(highest_number(prefix, digits), prefix),
	)
	while True:
		name = prefix + getseries(prefix, digits)
		if not frappe.db.exists("Employee", name):
			return name


def autoname(doc, method=None):
	"""Employee autoname hook (runs after HRMS's own naming and replaces it). A new employee needs a
	Group once any Group has a series; existing employees are not affected (no field-level reqd)."""
	series = series_by_group()
	group = doc.get("custom_payroll_group")
	if not group and series:
		frappe.throw(
			_("Group is mandatory for a new employee: it decides the Employee ID ({0}).").format(
				", ".join(f"{g} → {r.prefix}" for g, r in series.items())
			),
			frappe.MandatoryError,
			title=_("Missing Group"),
		)
	row = series.get(group)
	if not row:
		return
	doc.name = next_employee_id(row.prefix, row.digits)
	doc.employee = doc.name


def fill_groups_from_ids():
	"""Employees without a Group get the Group whose prefix their ID has (FTR00375 → Staff).
	Returns {group: count}. Employees that already have a Group are left alone."""
	filled = {}
	for group, row in series_by_group().items():
		frappe.db.sql(
			"""update `tabEmployee` set custom_payroll_group = %(group)s
			where ifnull(custom_payroll_group, '') = '' and name regexp %(pattern)s""",
			{"group": group, "pattern": _id_pattern(row.prefix)},
		)
		filled[group] = frappe.db.sql("select row_count()")[0][0]
	return filled


@frappe.whitelist()
def group_id_check():
	"""For HR to review (System Console: frappe.call("future.hr.employee_id.group_id_check")):
	employees with no Group, and employees whose ID prefix belongs to another Group."""
	frappe.only_for(("System Manager", "HR Manager"))
	series = series_by_group()
	prefix_group = {row.prefix: group for group, row in series.items()}
	no_group, mismatch = [], []
	for e in frappe.get_all("Employee", fields=["name", "employee_name", "custom_payroll_group", "status"]):
		if not e.custom_payroll_group:
			no_group.append(e)
			continue
		id_group = next(
			(g for p, g in prefix_group.items() if frappe.utils.cstr(e.name).startswith(p)),
			None,
		)
		if id_group and id_group != e.custom_payroll_group:
			mismatch.append({**e, "group_by_id": id_group})
	return {"no_group": no_group, "mismatch": mismatch}


def _format(prefix, digits, number):
	return f"{prefix}{number:0{digits}d}"


def _fits(name, row):
	return (
		bool(row) and frappe.db.sql("select %s regexp %s", (name, _id_pattern(row.prefix, row.digits)))[0][0]
	)


@frappe.whitelist()
def preview_employee_id(group):
	"""The ID the next employee of `group` would get now, without using it (None: no series)."""
	frappe.has_permission("Employee", "create", throw=True)
	row = series_by_group().get(group)
	if not row:
		return None
	number = highest_number(row.prefix, row.digits) + 1
	while frappe.db.exists("Employee", _format(row.prefix, row.digits, number)):
		number += 1
	return _format(row.prefix, row.digits, number)


def validate(doc, method=None):
	"""A saved employee's Group may change by plain save only when the ID still fits it (or the new
	Group has no series); otherwise change_group must rename the employee."""
	if doc.is_new() or doc.flags.changing_group or not doc.has_value_changed("custom_payroll_group"):
		return
	row = series_by_group().get(doc.custom_payroll_group)
	if row and not _fits(doc.name, row):
		frappe.throw(
			_(
				"Changing the Group to {0} changes the Employee ID to the {1} series. Change the Group from the Employee form, which asks to confirm the new ID."
			).format(frappe.bold(doc.custom_payroll_group), frappe.bold(row.prefix)),
			title=_("Employee ID changes"),
		)


@frappe.whitelist()
def change_group(employee, group):
	"""Set `employee`'s Group; when the ID does not fit the new Group's series, rename the employee to
	that series' next ID (all links follow). Returns the employee's (new) name."""
	frappe.only_for(("System Manager", "HR Manager"))
	row = series_by_group().get(group)
	if not row:
		frappe.throw(
			_("Group {0} has no Employee ID series in Future HR Settings.").format(frappe.bold(group))
		)
	doc = frappe.get_doc("Employee", employee)
	old_group = doc.custom_payroll_group
	doc.custom_payroll_group = group
	doc.flags.changing_group = True
	doc.save()
	if _fits(employee, row):
		return employee
	new_name = next_employee_id(row.prefix, row.digits)
	frappe.rename_doc("Employee", employee, new_name, force=True, show_alert=False)
	if not frappe.db.get_value("Employee", new_name, "custom_old_employee_code"):
		frappe.db.set_value(
			"Employee",
			new_name,
			"custom_old_employee_code",
			employee,
			update_modified=False,
		)
	frappe.get_doc("Employee", new_name).add_comment(
		"Info",
		_("Employee ID changed from {0} to {1} (Group {2} → {3}).").format(
			employee, new_name, old_group or "-", group
		),
	)
	return new_name
