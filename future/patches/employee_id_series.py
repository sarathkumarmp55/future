import frappe

from future.hr.employee_id import DEFAULT_SERIES, fill_groups_from_ids


def execute():
	"""Seed Employee ID by Group (Staff FTR, Consultant CST, Apprentice TRN; 5 digits) when empty,
	then give employees without a Group the one their ID prefix stands for."""
	frappe.reload_doc("future", "doctype", "employee_id_series")
	frappe.reload_doc("future", "doctype", "future_hr_settings")
	settings = frappe.get_single("Future HR Settings")
	if not settings.employee_id_series:
		for group, prefix, digits in DEFAULT_SERIES:
			settings.append("employee_id_series", {"payroll_group": group, "prefix": prefix, "digits": digits})
		settings.flags.ignore_permissions = True
		settings.flags.ignore_mandatory = True
		settings.save()
	filled = fill_groups_from_ids()
	print(f"Employee Group filled from ID: {filled}")
