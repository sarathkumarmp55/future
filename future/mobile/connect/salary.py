"""The session employee's current salary structure, for Future ESS's Salary Details (design §14).

The current structure is the employee's latest submitted Salary Structure Assignment on or before today.
Its amounts are HRMS's own: the salary slip preview the assignment form's "Preview Salary Slip" makes
(salary_structure.make_salary_slip with for_preview, a full month of payment days), so every formula and
condition is HRMS's and none is sent. It is posted on the current month (the assignment's from date when
that is later): most assignments start years back, where there is no Payroll Period (HRMS then leaves tax
out and says so) and that month's Additional Salary would be folded in. Nothing HRMS says while
previewing (msgprint) reaches the response, and no Salary Slip is saved.

Salary privacy applies as it does to payslips: the assignment is read only when frappe's permission
check (with future.hr.salary_privacy's hooks) lets the employee read it, which it does for their own
record; otherwise the payslips' 403 and message."""

import frappe
from frappe import _
from frappe.utils import flt, get_first_day, getdate, nowdate
from hrms.payroll.doctype.salary_structure.salary_structure import _make_salary_slip

from future.mobile.api.v1.payslip import _precision
from future.mobile.connect.context import connect_api, current_employee

ASSIGNMENT = "Salary Structure Assignment"


@connect_api(methods=["GET"])
def structure() -> dict | None:
	"""{from_date, currency, precision, base, earnings: [{component, amount}], deductions: [{component,
	amount}], gross, total_deductions, net}, or None when the employee has no assignment yet. Earnings
	and deductions are the rows that count towards the totals (no statistical or not-in-total
	component), in the structure's order."""
	employee = current_employee().name
	name = _current_assignment(employee)
	if not name:
		return None
	ssa = frappe.get_doc(ASSIGNMENT, name)
	if not _readable(ssa):
		frappe.throw(_("You can only view your own payslips."), frappe.PermissionError)
	posting_date = max(getdate(ssa.from_date), getdate(get_first_day(nowdate())))
	messages = list(frappe.local.message_log or [])
	try:
		slip = _make_salary_slip(
			ssa.salary_structure,
			employee=employee,
			posting_date=posting_date,
			for_preview=1,
			ignore_permissions=True,
		)
	finally:
		frappe.local.message_log = messages
	currency = ssa.currency or slip.currency
	precision = _precision(currency)
	return {
		"from_date": str(getdate(ssa.from_date)),
		"currency": currency,
		"precision": precision,
		"base": flt(ssa.base, precision),
		"earnings": _lines(slip.earnings, precision),
		"deductions": _lines(slip.deductions, precision),
		"gross": flt(slip.gross_pay, precision),
		"total_deductions": flt(slip.total_deduction, precision),
		"net": flt(slip.net_pay, precision),
	}


def _current_assignment(employee: str) -> str | None:
	rows = frappe.get_all(
		ASSIGNMENT,
		filters={"employee": employee, "docstatus": 1, "from_date": ("<=", nowdate())},
		pluck="name",
		order_by="from_date desc, creation desc",
		limit=1,
	)
	return rows[0] if rows else None


def _readable(ssa) -> bool:
	"""frappe's read check as the session user: role permissions, User Permissions and the
	has_permission hooks (salary privacy among them)."""
	return bool(frappe.has_permission(ASSIGNMENT, "read", doc=ssa))


def _lines(rows, precision: int) -> list[dict]:
	return [
		{"component": r.salary_component, "amount": flt(r.amount, precision)}
		for r in sorted(rows, key=lambda r: r.idx)
		if not r.statistical_component and not r.do_not_include_in_total
	]
