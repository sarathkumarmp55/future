"""Monthly CL/SL allocation for Future Connect: one submitted Leave Allocation per active employee
and leave type, covering exactly one calendar month. Leave types are not carried forward, so
unused days lapse at month end."""

from datetime import date

import frappe
from frappe.utils import get_first_day, get_last_day, getdate, nowdate

from future.mobile.connect.context import get_settings


def allocate_month(month_start: date | None = None) -> int:
	"""Allocate the configured CL and SL days for the month of `month_start` (default: this month).

	Idempotent: an employee/type that already has an allocation starting that day is skipped.
	One employee's failure is logged and does not stop the rest. Returns allocations created.
	"""
	month_start = get_first_day(getdate(month_start or nowdate()))
	month_end = get_last_day(month_start)
	settings = get_settings()
	created = 0
	for leave_type, days in (
		(settings.cl_leave_type, settings.cl_days_per_month),
		(settings.sl_leave_type, settings.sl_days_per_month),
	):
		if not leave_type or not days:
			continue
		if not frappe.db.exists("Leave Type", leave_type):
			frappe.log_error(
				title="Future Connect allocation skipped",
				message=f"Leave Type {leave_type!r} does not exist; nothing allocated for {month_start}.",
			)
			continue
		for employee in _active_employees(month_end):
			created += _allocate(employee, leave_type, days, month_start, month_end)
	return created


def _active_employees(month_end) -> list[str]:
	return frappe.get_all(
		"Employee",
		filters={"status": "Active", "date_of_joining": ["<=", month_end]},
		pluck="name",
	)


def _allocate(employee, leave_type, days, month_start, month_end) -> int:
	if frappe.db.exists(
		"Leave Allocation",
		{"employee": employee, "leave_type": leave_type, "from_date": month_start, "docstatus": ["!=", 2]},
	):
		return 0
	savepoint = "connect_allocation"
	frappe.db.savepoint(savepoint)
	try:
		doc = frappe.get_doc(
			{
				"doctype": "Leave Allocation",
				"employee": employee,
				"leave_type": leave_type,
				"from_date": month_start,
				"to_date": month_end,
				"new_leaves_allocated": days,
			}
		)
		doc.insert(ignore_permissions=True)
		doc.submit()
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		frappe.log_error(
			title="Future Connect allocation failed",
			message=f"{employee} / {leave_type} / {month_start}\n\n{frappe.get_traceback()}",
		)
		return 0
	return 1
