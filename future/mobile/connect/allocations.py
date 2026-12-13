"""Monthly CL/SL allocation for Future Connect: one submitted Leave Allocation per active employee
and leave type, covering exactly one calendar month. Leave types are not carried forward, so
unused days lapse at month end."""

from datetime import date

import frappe
from frappe.utils import add_days, cint, get_first_day, get_last_day, getdate, nowdate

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


# Comp-off validity. Each approved Compensatory Leave Request must lapse comp_off_valid_days after its
# own worked date. HRMS either creates a fresh Leave Allocation for the request (valid to the end of
# the leave period) or, when an allocation of that type already covers the day after the work, adds the
# days to it. HRMS forbids overlapping allocations of one type, so a second comp-off cannot get an
# allocation of its own; each request's days live in their own Leave Ledger Entry instead, and those
# entries carry the expiry the balance is computed from.
_COMP_OFF_FLAG = "future_connect_comp_off"


def _comp_off_expiry(request):
	settings = get_settings()
	if not settings.comp_off_leave_type or request.leave_type != settings.comp_off_leave_type:
		return None
	return add_days(getdate(request.work_from_date), cint(settings.comp_off_valid_days))


def remember_comp_off(doc, method=None):
	"""Compensatory Leave Request before_submit: note its expiry, and whether HRMS will merge it into
	an allocation that already exists, for the Leave Allocation hook and `apply_comp_off_expiry`."""
	expiry = _comp_off_expiry(doc)
	if not expiry:
		return
	existing = frappe.db.get_value(
		"Leave Allocation",
		{
			"employee": doc.employee,
			"leave_type": doc.leave_type,
			"from_date": ("<=", add_days(doc.work_end_date, 1)),
			"to_date": (">=", add_days(doc.work_end_date, 1)),
			"docstatus": 1,
		},
	)
	frappe.flags[_COMP_OFF_FLAG] = {"expiry": expiry, "merged_into": existing}


def set_comp_off_expiry(doc, method=None):
	"""Leave Allocation validate: an allocation HRMS creates for a comp-off request ends on the
	request's expiry. Any other allocation is left alone."""
	pending = frappe.flags.get(_COMP_OFF_FLAG)
	if not pending or pending["merged_into"] or doc.leave_type != get_settings().comp_off_leave_type:
		return
	if doc.is_new():
		doc.to_date = pending["expiry"]


def apply_comp_off_expiry(doc, method=None):
	"""Compensatory Leave Request on_submit (after HRMS): when the days were added to an existing
	allocation, give that request's ledger entry its own expiry and let the allocation run to the
	latest one."""
	pending = frappe.flags.pop(_COMP_OFF_FLAG, None)
	if not pending or not pending["merged_into"]:
		return
	expiry = pending["expiry"]
	frappe.db.set_value(
		"Leave Ledger Entry",
		{
			"transaction_type": "Leave Allocation",
			"transaction_name": pending["merged_into"],
			"from_date": add_days(doc.work_end_date, 1),
			"is_expired": 0,
			"docstatus": 1,
		},
		"to_date",
		expiry,
	)
	if getdate(frappe.db.get_value("Leave Allocation", pending["merged_into"], "to_date")) < getdate(expiry):
		frappe.db.set_value("Leave Allocation", pending["merged_into"], "to_date", expiry)
