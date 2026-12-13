"""Payslips of the session employee (Plan 4): the yearly list, one slip's detail and its PDF.

Own and submitted only: a missing slip, someone else's, a draft and a cancelled one all get the
same PermissionError (403), so names cannot be probed. The Salary Slip hooks
(future.mobile.utils.payslip_access) apply the same rule on the desk, REST and HRMS paths (PD9).

The PDF is raw application/pdf (PD10) from frappe's download_pdf, with HRMS's print format rule
(meta.default_print_format or "Standard"), the slip's or the default letter head and the session
language. Nothing the client sends reaches the print: format, letterhead, no_letterhead, key and
pdf_generator are never forwarded.

Salary component formulas and conditions are never sent."""

import builtins

import frappe
from frappe import _
from frappe.model.meta import get_field_precision
from frappe.utils import cint, flt, getdate

from future.mobile.utils.session import get_session_employee

DOCTYPE = "Salary Slip"
MIN_YEAR, MAX_YEAR = 2000, 2100
# Print arguments a caller might add to the request; download_pdf's permission check reads `key`
# from form_dict itself, so they are dropped before printing.
CLIENT_PRINT_ARGS = ("format", "letterhead", "no_letterhead", "key", "pdf_generator", "settings")
SUMMARY_FIELDS = [
	"name",
	"start_date",
	"end_date",
	"posting_date",
	"currency",
	"gross_pay",
	"total_deduction",
	"net_pay",
	"rounded_total",
	"status",
]


# slips validates `year` itself (docstring): an annotation would swap its "Invalid year." for frappe's type error.
@frappe.whitelist(methods=["GET"])  # nosemgrep
def slips(year=None) -> dict:
	"""Published as payslip.list. The session employee's submitted slips of `year` (by start_date, PD13; default: the newest
	year with a slip), newest first: {"year", "years": the years with a slip, descending, "slips":
	[{name, start_date, end_date, posting_date, currency, precision, gross_pay, total_deduction,
	net_pay, rounded_total, rounding_disabled, status: "Submitted" | "Withheld"}]}.
	`rounding_disabled` is Payroll Settings' (_rounding_disabled); HRMS's payroll bank entry pays
	net_pay either way, so the app shows net_pay as the pay. `year` is an int or digit string in 2000-2100
	(unannotated, so a bad one gets this module's "Invalid year." rather than frappe's type error).
	"""
	employee = get_session_employee()
	year = _parse_year(year)
	rounding_disabled = _rounding_disabled()
	rows = frappe.get_all(
		DOCTYPE,
		filters={"employee": employee, "docstatus": 1},
		fields=SUMMARY_FIELDS,
		order_by="start_date desc, name desc",
	)
	years = sorted({getdate(r.start_date).year for r in rows}, reverse=True)
	if year is None and years:
		year = years[0]
	return {
		"year": year,
		"years": years,
		"slips": [_summary(r, rounding_disabled) for r in rows if getdate(r.start_date).year == year],
	}


@frappe.whitelist(methods=["GET"])
def get(name: str) -> dict:
	"""One of the session employee's submitted slips: the header, totals and the earnings and
	deductions that count towards them (no statistical or not-in-total rows), in slip order.
	`rounding_disabled` as in `slips`."""
	doc = _own_submitted(name)
	precision = _precision(doc.currency)
	rounding_disabled = _rounding_disabled()
	return {
		"name": doc.name,
		"employee_name": doc.employee_name,
		"designation": doc.designation,
		"department": doc.department,
		"start_date": str(doc.start_date),
		"end_date": str(doc.end_date),
		"posting_date": str(doc.posting_date) if doc.posting_date else None,
		"currency": doc.currency,
		"precision": precision,
		"total_working_days": flt(doc.total_working_days),
		"payment_days": flt(doc.payment_days),
		"gross_pay": flt(doc.gross_pay, precision),
		"total_deduction": flt(doc.total_deduction, precision),
		"net_pay": flt(doc.net_pay, precision),
		"rounded_total": flt(doc.rounded_total, precision),
		"rounding_disabled": rounding_disabled,
		"total_in_words": doc.total_in_words or "",
		"status": doc.status,
		"earnings": _lines(doc.earnings, precision),
		"deductions": _lines(doc.deductions, precision),
	}


@frappe.whitelist(methods=["GET"])
def pdf(name: str) -> None:
	"""The slip's PDF as the raw response (application/pdf), named Payslip-YYYY-MM.pdf."""
	from frappe.utils.print_format import download_pdf

	doc = _own_submitted(name)
	for arg in CLIENT_PRINT_ARGS:
		frappe.form_dict.pop(arg, None)
	download_pdf(
		DOCTYPE,
		doc.name,
		format=frappe.get_meta(DOCTYPE).default_print_format or "Standard",
		doc=doc,
		no_letterhead=0,
		letterhead=None,
		language=frappe.local.lang,
	)
	frappe.local.response.filename = f"Payslip-{getdate(doc.start_date):%Y-%m}.pdf"


def _own_submitted(name):
	"""The slip, when it is the session employee's own and submitted; otherwise (missing, someone
	else's, draft, cancelled) the same PermissionError."""
	employee = get_session_employee()
	row = (
		frappe.db.get_value(DOCTYPE, name, ["employee", "docstatus"], as_dict=True)
		if isinstance(name, str) and name
		else None
	)
	if not row or row.employee != employee or row.docstatus != 1:
		frappe.throw(_("You can only view your own payslips."), frappe.PermissionError)
	return frappe.get_doc(DOCTYPE, name)


def _parse_year(year) -> int | None:
	if year is None or year == "":
		return None
	if isinstance(year, bool):
		_invalid_year()
	if isinstance(year, str):
		if not year.strip().isdigit():
			_invalid_year()
		year = cint(year.strip())
	if not isinstance(year, int) or not MIN_YEAR <= year <= MAX_YEAR:
		_invalid_year()
	return year


def _invalid_year():
	frappe.throw(_("Invalid year."))


def _precision(currency: str | None) -> int:
	"""frappe's precision for a slip amount in `currency` (3 for OMR where the number format says
	so)."""
	return cint(get_field_precision(frappe.get_meta(DOCTYPE).get_field("net_pay"), currency=currency))


def _summary(row, rounding_disabled: bool) -> dict:
	precision = _precision(row.currency)
	return {
		"name": row.name,
		"start_date": str(row.start_date),
		"end_date": str(row.end_date),
		"posting_date": str(row.posting_date) if row.posting_date else None,
		"currency": row.currency,
		"precision": precision,
		"gross_pay": flt(row.gross_pay, precision),
		"total_deduction": flt(row.total_deduction, precision),
		"net_pay": flt(row.net_pay, precision),
		"rounded_total": flt(row.rounded_total, precision),
		"rounding_disabled": rounding_disabled,
		"status": row.status,
	}


def _rounding_disabled() -> bool:
	"""Payroll Settings' disable_rounded_total: HRMS's own rule (SalarySlip.is_rounding_total_disabled)
	for whether a slip's total in words uses rounded_total or net_pay. Site-wide; a slip has no
	setting of its own. (PayrollEntry.make_bank_entry pays net_pay, unrounded, either way.)"""
	return bool(cint(frappe.db.get_single_value("Payroll Settings", "disable_rounded_total")))


def _lines(rows, precision: int) -> builtins.list[dict]:
	"""Earnings or deductions that count towards the totals, in idx order. Only these three keys:
	never formula or condition."""
	return [
		{"component": r.salary_component, "abbr": r.abbr, "amount": flt(r.amount, precision)}
		for r in sorted(rows, key=lambda r: r.idx)
		if not r.statistical_component and not r.do_not_include_in_total
	]


# Published as `future.mobile.api.v1.payslip.list`. From here on the module global `list` is `slips`, and
# functions resolve globals when they run (annotations too, lazily under PEP 649), so code in this
# module uses `builtins.list`, never the bare name.
list = slips
