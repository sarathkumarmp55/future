"""Comp-off credit requests (Compensatory Leave Request) for the caller, created from the app."""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

from future.mobile.connect.chain import CLR_REJECTED_FIELD
from future.mobile.connect.context import connect_api, current_employee, get_settings
from future.mobile.utils.dates import parse_date

DOCTYPE = "Compensatory Leave Request"


@connect_api(methods=["POST"])
def request(work_date: str, reason: str = "", half_day: int = 0) -> dict:
	"""A draft Compensatory Leave Request for the caller's own holiday/week-off work. HRMS's checks
	(holiday or week off, present attendance) run and their sentence is raised as ValidationError;
	the approval chain's after_insert hook routes it."""
	employee = current_employee()
	leave_type = get_settings().comp_off_leave_type
	if not leave_type:
		frappe.throw(_("Comp-off is not set up. Contact HR."))
	day = parse_date(work_date)
	half_day = cint(half_day)
	doc = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"employee": employee.name,
			"leave_type": leave_type,
			"work_from_date": day,
			"work_end_date": day,
			"half_day": half_day,
			"half_day_date": day if half_day else None,
			"reason": (reason or "").strip() or _("Worked on a holiday"),
		}
	)
	# HRMS grants the Employee role create on this doctype, so this is the caller's own
	# permission (no ignore_permissions); employee is fixed to the caller above.
	doc.insert()
	return {"name": doc.name, "status": _status(doc)}


@connect_api(methods=["GET"])
def requests() -> list[dict]:
	"""The caller's own comp-off credit requests, newest first."""
	employee = current_employee()
	rows = frappe.get_all(
		DOCTYPE,
		filters={"employee": employee.name},
		fields=["name", "work_from_date", "reason", "docstatus", CLR_REJECTED_FIELD, "creation"],
		order_by="creation desc, name desc",
	)
	return [
		{
			"name": r.name,
			"work_date": str(r.work_from_date),
			"reason": r.reason,
			"status": _status(r),
			"creation": r.creation,
		}
		for r in rows
	]


def _status(row) -> str:
	if row.docstatus == 1:
		return "Approved"
	if row.docstatus == 2:
		return "Cancelled"
	if cint(row.get(CLR_REJECTED_FIELD)):
		return "Rejected"
	return "Pending"


@connect_api(methods=["GET"])
def availed() -> dict:
	"""Approved comp-off leave the caller has taken in the current leave period, newest first."""
	employee = current_employee()
	leave_type = get_settings().comp_off_leave_type
	if not leave_type:
		return {"rows": [], "total": 0.0}
	start, end = _leave_period(employee.company)
	rows = frappe.get_all(
		"Leave Application",
		filters={
			"employee": employee.name,
			"leave_type": leave_type,
			"docstatus": 1,
			"status": "Approved",
			"from_date": ["<=", end],
			"to_date": [">=", start],
		},
		fields=["name", "from_date", "to_date", "total_leave_days"],
		order_by="from_date desc, creation desc",
	)
	out = [
		{
			"name": r.name,
			"from_date": str(r.from_date),
			"to_date": str(r.to_date),
			"days": flt(r.total_leave_days),
		}
		for r in rows
	]
	return {"rows": out, "total": float(sum(r["days"] for r in out))}


def _leave_period(company: str):
	"""The active Leave Period covering today (HRMS), else the calendar year."""
	from hrms.hr.utils import get_leave_period

	today = getdate(nowdate())
	for period in get_leave_period(today, today, company) or []:
		if getdate(period.from_date) <= today <= getdate(period.to_date):
			return getdate(period.from_date), getdate(period.to_date)
	return today.replace(month=1, day=1), today.replace(month=12, day=31)
