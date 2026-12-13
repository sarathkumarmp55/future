import frappe

from future.mobile.connect.context import get_settings


def execute():
	"""CL and SL are allocated month by month and must lapse, so they never carry forward."""
	settings = get_settings()
	for leave_type in {settings.cl_leave_type, settings.sl_leave_type}:
		if leave_type and frappe.db.exists("Leave Type", leave_type):
			frappe.db.set_value("Leave Type", leave_type, "is_carry_forward", 0)
