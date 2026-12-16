"""Consultants: who they are, their Monthly Consultant Off (MCO) leave and its balance.

A consultant is an Employee whose Group (custom_payroll_group) is exactly Future HR Settings
"Consultant Group". MCO is allowed negative and needs no allocation: the balance is computed from
attendance and the last submitted Consultant Fee Run, the same way the fee run pays for it.
"""

from datetime import date

import frappe
from frappe import _
from frappe.utils import add_days, flt, get_first_day, getdate

from future.future.doctype.consultant_fee_run.consultant_fee_run import WORKED
from future.hr.cycle import hr_setting

DEFAULT_GROUP = "Consultant"
DEFAULT_PER_MONTH = 4


def consultant_group() -> str:
	return hr_setting("consultant_payroll_group") or DEFAULT_GROUP


def is_consultant(employee: str) -> bool:
	group = frappe.db.get_value("Employee", employee, "custom_payroll_group")
	return bool(group) and group == consultant_group()


def mco_leave_type() -> str | None:
	return frappe.db.get_single_value("Future Connect Settings", "mco_leave_type") or None


def _carry_in(employee: str, month_start) -> float:
	"""leave_closing of the latest submitted fee run before this month."""
	rows = frappe.db.sql(
		"""select i.leave_closing from `tabConsultant Fee Run Item` i
		inner join `tabConsultant Fee Run` r on r.name = i.parent
		where i.employee = %s and r.docstatus = 1 and r.fee_month < %s
		order by r.fee_month desc limit 1""",
		(employee, month_start),
	)
	return flt(rows[0][0]) if rows else 0.0


def mco_balance(employee: str, day: date | None = None) -> dict:
	"""MCO days left this month: carry_in + per_month - off_days (may be negative).

	Counted exactly as the Consultant Fee Run counts the month: from the 1st (not the joining date)
	up to the day before `day`; with no submitted attendance in that range nothing is counted as
	off (the fee run pays such a consultant in full)."""
	day = getdate(day)
	month_start = getdate(get_first_day(day))
	end = getdate(add_days(day, -1))
	counted = max((end - month_start).days + 1, 0)
	off_days = 0.0
	if counted:
		rows = frappe.get_all(
			"Attendance",
			filters={
				"employee": employee,
				"docstatus": 1,
				"attendance_date": ["between", [month_start, end]],
			},
			fields=["status"],
		)
		if rows:
			off_days = max(counted - sum(WORKED.get(r.status, 0) for r in rows), 0)
	carry_in = _carry_in(employee, month_start)
	per_month = flt(hr_setting("consultant_leaves_per_month", DEFAULT_PER_MONTH))
	return {
		"carry_in": carry_in,
		"per_month": per_month,
		"off_days": off_days,
		"available": carry_in + per_month - off_days,
	}


def validate_consultant_leave(doc) -> None:
	"""A consultant may apply only for MCO or an unpaid leave type; staff may not use MCO.

	Checked on a new request or when its employee or leave type changes."""
	if not doc.leave_type:
		return  # the mandatory check reports it
	if not (doc.is_new() or doc.has_value_changed("leave_type") or doc.has_value_changed("employee")):
		return  # spec 5.6: existing requests are not touched (approve/reject is a submit, so a validate)
	mco = mco_leave_type()
	if is_consultant(doc.employee):
		if (mco and doc.leave_type == mco) or frappe.db.get_value("Leave Type", doc.leave_type, "is_lwp"):
			return
		frappe.throw(_("A consultant can apply only for Consultant Off or Leave Without Pay."))
	elif mco and doc.leave_type == mco:
		frappe.throw(_("Consultant Off is only for consultants."))
