"""Monthly CL/SL allocation for Future Connect: one submitted Leave Allocation per active employee
and leave type, covering exactly one calendar month. Leave types are not carried forward, so
unused days lapse at month end."""

from datetime import date

import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, flt, get_first_day, get_last_day, getdate, nowdate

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
# days to it (a second allocation is impossible: HRMS rejects overlapping allocations of one type).
#
# So: a fresh allocation is cut to the request's expiry; a merged one keeps its ledger entries as HRMS
# made them and only runs on to the latest expiry. The daily `expire_comp_offs` then posts an HRMS-style
# expiry Leave Ledger Entry for each comp-off, for its own unused days only. HRMS's own
# process_expired_allocation never expires such a merged allocation (it skips an allocation with more
# than one ledger entry), hence this job.
_COMP_OFF_FLAG = "future_connect_comp_off"
EXPIRED_FIELD = "future_comp_off_expired"


def _comp_off_expiry(request):
	settings = get_settings()
	if not settings.comp_off_leave_type or request.leave_type != settings.comp_off_leave_type:
		return None
	return add_days(getdate(request.work_from_date), cint(settings.comp_off_valid_days))


def _comp_off_days(request) -> float:
	days = date_diff(request.work_end_date, request.work_from_date) + 1
	return days - 0.5 if request.half_day else days


def remember_comp_off(doc, method=None):
	"""Compensatory Leave Request before_submit: note its expiry, and whether HRMS will merge it into
	an allocation that already exists, for the Leave Allocation hook and `apply_comp_off_expiry`.
	Keyed by request, and replaced at the next submit, so a failed submit leaves nothing that matters."""
	frappe.flags.pop(_COMP_OFF_FLAG, None)
	expiry = _comp_off_expiry(doc)
	if not expiry:
		return
	valid_from = add_days(doc.work_end_date, 1)
	existing = frappe.db.get_value(
		"Leave Allocation",
		{
			"employee": doc.employee,
			"leave_type": doc.leave_type,
			"from_date": ("<=", valid_from),
			"to_date": (">=", valid_from),
			"docstatus": 1,
		},
	)
	frappe.flags[_COMP_OFF_FLAG] = {
		"request": doc.name,
		"employee": doc.employee,
		"valid_from": getdate(valid_from),
		"expiry": expiry,
		"merged_into": existing,
	}


def set_comp_off_expiry(doc, method=None):
	"""Leave Allocation validate: the allocation HRMS creates for a comp-off request ends on the
	request's expiry. Any other allocation is left alone."""
	pending = frappe.flags.get(_COMP_OFF_FLAG)
	if (
		pending
		and not pending["merged_into"]
		and doc.is_new()
		and doc.employee == pending["employee"]
		and doc.leave_type == get_settings().comp_off_leave_type
		and getdate(doc.from_date) == pending["valid_from"]
	):
		doc.to_date = pending["expiry"]


def apply_comp_off_expiry(doc, method=None):
	"""Compensatory Leave Request on_submit (after HRMS): when the days were added to an existing
	allocation that ends before this request's expiry, let the allocation (and every ledger entry of
	it, as HRMS ties them all to the allocation's to_date) run to that expiry."""
	pending = frappe.flags.pop(_COMP_OFF_FLAG, None)
	if not pending or pending["request"] != doc.name or not pending["merged_into"]:
		return
	name, expiry = pending["merged_into"], pending["expiry"]
	if getdate(frappe.db.get_value("Leave Allocation", name, "to_date")) >= getdate(expiry):
		return
	frappe.db.set_value("Leave Allocation", name, "to_date", expiry, update_modified=False)
	# Submitted ledger rows have no editable fields, so this is a direct write; it only moves the end
	# date of the allocation's own (non-expiry) entries, which is what HRMS would have written had the
	# allocation been created with this to_date.
	frappe.db.set_value(
		"Leave Ledger Entry",
		{"transaction_type": "Leave Allocation", "transaction_name": name, "is_expired": 0, "docstatus": 1},
		"to_date",
		expiry,
		update_modified=False,
	)


def block_cancel_after_expiry(doc, method=None):
	"""Compensatory Leave Request before_cancel: once the expiry job has handled a comp-off, HRMS's
	reversal would take its days out a second time."""
	if doc.get(EXPIRED_FIELD):
		frappe.throw(_("This comp-off has already expired and cannot be cancelled."))


def expire_comp_offs(today=None) -> int:
	"""Daily: post the expiry entry for every comp-off whose validity has passed.

	Idempotent through a read-only Check on the request (`future_comp_off_expired`), set once its
	expiry has been handled, whether or not any days were left to expire. Only submitted requests of
	the comp-off leave type; a cancelled request is skipped (HRMS's cancel already took its days out).
	Leave taken is consumed first-in-first-out: it eats the earliest-expiring comp-off of the
	allocation first, counting only leave taken up to that comp-off's expiry. Returns entries posted.
	"""
	settings = get_settings()
	if not settings.comp_off_leave_type:
		return 0
	today = getdate(today or nowdate())
	requests = frappe.get_all(
		"Compensatory Leave Request",
		filters={"docstatus": 1, "leave_type": settings.comp_off_leave_type, "leave_allocation": ["is", "set"]},
		fields=["name", "employee", "leave_allocation", "work_from_date", "work_end_date", "half_day", EXPIRED_FIELD],
		order_by="work_from_date, name",
	)
	posted = 0
	for request in requests:
		expiry = _comp_off_expiry(frappe._dict(request, leave_type=settings.comp_off_leave_type))
		if request[EXPIRED_FIELD] or getdate(expiry) >= today:
			continue
		savepoint = "connect_comp_off_expiry"
		frappe.db.savepoint(savepoint)
		try:
			posted += _expire_one(request, expiry, requests)
		except Exception:
			frappe.db.rollback(save_point=savepoint)
			frappe.log_error(
				title="Future Connect comp-off expiry failed",
				message=f"{request.name}\n\n{frappe.get_traceback()}",
			)
	return posted


def _expire_one(request, expiry, requests) -> int:
	from hrms.hr.doctype.leave_application.leave_application import get_leaves_for_period
	from hrms.hr.doctype.leave_ledger_entry.leave_ledger_entry import create_leave_ledger_entry

	leave_type = get_settings().comp_off_leave_type
	allocation = frappe.get_doc("Leave Allocation", request.leave_allocation)
	# Comp-offs of this allocation that run out no later than this one (and so are used up first).
	earlier = sum(
		_comp_off_days(other)
		for other in requests
		if other.leave_allocation == request.leave_allocation
		and other.name != request.name
		and (getdate(other.work_from_date), other.name) < (getdate(request.work_from_date), request.name)
	)
	taken = -flt(get_leaves_for_period(request.employee, leave_type, allocation.from_date, expiry))
	unused = _comp_off_days(request) - min(max(taken - earlier, 0), _comp_off_days(request))
	# HRMS's own expiry may already have emptied a single-entry allocation.
	if unused > 0 and not allocation.expired:
		create_leave_ledger_entry(
			allocation,
			{
				"leaves": -unused,
				"transaction_name": allocation.name,
				"transaction_type": "Leave Allocation",
				"from_date": expiry,
				"to_date": expiry,
				"is_carry_forward": 0,
				"is_expired": 1,
			},
		)
	frappe.db.set_value("Compensatory Leave Request", request.name, EXPIRED_FIELD, 1, update_modified=False)
	return 1 if unused > 0 and not allocation.expired else 0
