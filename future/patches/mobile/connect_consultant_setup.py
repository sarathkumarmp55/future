import frappe

LEAVE_TYPE = "Monthly Consultant Off"


def setup():
	"""The MCO Leave Type (negative balance allowed, paid, no allocation) and the two settings that name it
	and the consultant Group. Safe to run again: only fills what is empty."""
	if not frappe.db.exists("Leave Type", LEAVE_TYPE):
		frappe.get_doc(
			{
				"doctype": "Leave Type",
				"leave_type_name": LEAVE_TYPE,
				"allow_negative": 1,
				"is_lwp": 0,
				"max_leaves_allowed": 0,
			}
		).insert(ignore_permissions=True)
	if not frappe.db.get_single_value("Future Connect Settings", "mco_leave_type"):
		frappe.db.set_single_value("Future Connect Settings", "mco_leave_type", LEAVE_TYPE)
	if not frappe.db.get_single_value("Future HR Settings", "consultant_payroll_group"):
		frappe.db.set_single_value("Future HR Settings", "consultant_payroll_group", "Consultant")


def execute():
	setup()
