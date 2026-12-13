"""Monthly CL/SL allocation for Future Connect: one submitted Leave Allocation per active employee
and leave type, covering exactly one calendar month. Leave types are not carried forward, so
unused days lapse at month end."""

from datetime import date

import frappe
from frappe.utils import add_days, cint, get_first_day, get_last_day, getdate, nowdate

from future.mobile.connect.context import get_settings


def enqueue_monthly():
	"""Cron entry: run `allocate_month` on the long queue instead of inline."""
	frappe.enqueue("future.mobile.connect.allocations.allocate_month", queue="long", timeout=3600)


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
		for employee in _active_employees(month_start, month_end, cint(settings.joiner_cutoff_day)):
			created += _allocate(employee, leave_type, days, month_start, month_end)
	return created


def _active_employees(month_start, month_end, cutoff_day=0) -> list[str]:
	"""Active employees who joined by month end; with a cutoff day, those joining in the month after
	that day are left out (0 = never)."""
	rows = frappe.get_all(
		"Employee",
		filters={"status": "Active", "date_of_joining": ["<=", month_end]},
		fields=["name", "date_of_joining"],
	)
	out = []
	for row in rows:
		joined = getdate(row.date_of_joining)
		if cutoff_day > 0 and joined >= month_start and joined.day > cutoff_day:
			continue
		out.append(row.name)
	return out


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


# Comp-off validity. All of an employee's comp-off days in one Leave Allocation expire together,
# comp_off_valid_days after the LATEST worked date merged into it. HRMS either creates a fresh
# allocation for a Compensatory Leave Request or adds the days to an allocation that already covers
# the day after the work (a second allocation is impossible: HRMS rejects overlapping allocations of
# one type). Either way the allocation's to_date becomes max(its to_date, work_end_date + valid days)
# and never shortens, with its ledger entries following it as HRMS ties them to the allocation.
_COMP_OFF_FLAG = "future_connect_comp_off"


def _comp_off_expiry(request):
	settings = get_settings()
	if not settings.comp_off_leave_type or request.leave_type != settings.comp_off_leave_type:
		return None
	return add_days(getdate(request.work_end_date or request.work_from_date), cint(settings.comp_off_valid_days))


def remember_comp_off(doc, method=None):
	"""Compensatory Leave Request before_submit: note its expiry for the Leave Allocation hook and
	`apply_comp_off_expiry`. Replaced at every submit and checked on employee/type/from_date, so a
	failed submit leaves nothing that matters."""
	frappe.flags.pop(_COMP_OFF_FLAG, None)
	expiry = _comp_off_expiry(doc)
	if expiry:
		frappe.flags[_COMP_OFF_FLAG] = {
			"request": doc.name,
			"employee": doc.employee,
			"valid_from": getdate(add_days(doc.work_end_date, 1)),
			"expiry": expiry,
		}


def set_comp_off_expiry(doc, method=None):
	"""Leave Allocation validate: the allocation HRMS creates for a comp-off request ends on the
	request's expiry. Any other allocation is left alone."""
	pending = frappe.flags.get(_COMP_OFF_FLAG)
	if (
		pending
		and doc.is_new()
		and doc.employee == pending["employee"]
		and doc.leave_type == get_settings().comp_off_leave_type
		and getdate(doc.from_date) == pending["valid_from"]
	):
		doc.to_date = pending["expiry"]


def apply_comp_off_expiry(doc, method=None):
	"""Compensatory Leave Request on_submit (after HRMS): when the days were added to an existing
	allocation that ends before this request's expiry, move the allocation, and every ledger entry of
	it, to that expiry."""
	pending = frappe.flags.pop(_COMP_OFF_FLAG, None)
	if not pending or pending["request"] != doc.name or not doc.leave_allocation:
		return
	name, expiry = doc.leave_allocation, pending["expiry"]
	if getdate(frappe.db.get_value("Leave Allocation", name, "to_date")) >= getdate(expiry):
		return
	frappe.db.set_value("Leave Allocation", name, "to_date", expiry, update_modified=False)
	# Submitted ledger rows have no editable fields, so this is a direct write; it only moves the end
	# date of the allocation's own entries, which is what HRMS would have written had the allocation
	# been created with this to_date.
	frappe.db.set_value(
		"Leave Ledger Entry",
		{"transaction_type": "Leave Allocation", "transaction_name": name, "is_expired": 0, "docstatus": 1},
		"to_date",
		expiry,
		update_modified=False,
	)
