"""Employee Advances of the session employee (Plan 4): the outstanding balance and requesting an
advance. The list, detail, timeline and withdraw are the `requests` endpoints, kind "advance".

Advances are not decided in the app (PD4): an Expense Approver or finance user submits and pays
them in the desk.

PD8: when the company has no advance account, or one that is not Receivable (stock HRMS defaults
it to a Payable one), creating is refused early with one plain sentence instead of HRMS's message
with links on save.

PD15, idempotent: a create carries the app's request id (one per form session, reused on every
retry). A known id answers with the advance it made (`duplicate: true`) and writes nothing.

Nothing the client sends decides who the advance is for, which company, account or currency it
books to: the employee is the session's, the rest comes from the Employee and the Company."""

import frappe
from frappe import _
from frappe.utils import flt, nowdate

from future.mobile.kinds import get_kind
from future.mobile.kinds.advance import DOCTYPE, advance_precision, advance_totals, outstanding_advances
from future.mobile.utils.request_input import (
	REQUEST_ID_FIELD,
	REQUEST_ID_RE,
	create_once,
	invalid,
	parse_amount,
)
from future.mobile.utils.session import get_session_employee

MAX_PURPOSE_LENGTH = 1000
DUPLICATE_SAVEPOINT = "hr_api_advance_create"


@frappe.whitelist(methods=["GET"])
def balance() -> dict:
	"""The session employee's outstanding advances (kinds.advance.outstanding_advances, HRMS's
	get_employee_advance_balance query: submitted, Paid or Unpaid, with something paid), newest
	first: {"currency": the company currency, "precision", "total": the sum of the balances in the
	company currency, "totals": [{currency, precision, total}] one per currency (company currency
	first), "unavailable": the PD8 sentence | None, "advances": [{name, purpose, posting_date,
	currency, precision, advance_amount, paid_amount, balance_amount, status}]}.

	Advances requested in the app are in the company currency; one made in the desk may be in
	another. `total` never adds those in (it is labelled with the company currency, and app builds
	already released show it as such); each row and `totals` carry their own currency.

	The employee is the session's (get_session_employee); nothing the client sends reaches the
	query."""
	employee = get_session_employee()
	company = frappe.db.get_value("Employee", employee, "company")
	currency = company and frappe.get_cached_value("Company", company, "default_currency")
	precision = advance_precision(currency)
	rows = outstanding_advances(employee)
	advances = []
	for r in rows:
		row_currency = r.currency or currency
		row_precision = advance_precision(row_currency)
		advances.append(
			{
				"name": r.name,
				"purpose": r.purpose or "",
				"posting_date": str(r.posting_date) if r.posting_date else None,
				"currency": row_currency,
				"precision": row_precision,
				"advance_amount": flt(r.advance_amount, row_precision),
				"paid_amount": flt(r.paid_amount, row_precision),
				"balance_amount": flt(r.balance_amount, row_precision),
				"status": r.status,
			}
		)
	totals = advance_totals(rows, currency)
	return {
		"currency": currency,
		"precision": precision,
		"total": next((t["total"] for t in totals if t["currency"] == currency), flt(0, precision)),
		"totals": totals,
		"unavailable": unavailable(company),
		"advances": advances,
	}


@frappe.whitelist(methods=["POST"])
def create(purpose: str, amount: str, request_id: str = "") -> dict:
	"""Request an advance for the session employee: `purpose`, `amount` (a fixed-precision string,
	"50.000"), `request_id` (PD15). -> {"name", "status": "Open", "duplicate": bool}. In the company
	currency at exchange rate 1, dated today, with the caller's own permissions. Other form fields
	are ignored (frappe passes only the named arguments)."""
	employee = get_session_employee()
	request_id = (request_id or "").strip() if isinstance(request_id, str) else invalid()
	if request_id and not REQUEST_ID_RE.fullmatch(request_id):
		invalid()
	if request_id:
		existing = _existing(employee, request_id)
		if existing:
			return existing

	company = frappe.db.get_value("Employee", employee, "company")
	sentence = unavailable(company)
	if sentence:
		frappe.throw(sentence)
	purpose = purpose.strip() if isinstance(purpose, str) else invalid()
	if not purpose:
		frappe.throw(_("Enter the purpose of the advance."))
	if len(purpose) > MAX_PURPOSE_LENGTH:
		frappe.throw(_("Purpose is too long."))
	currency = frappe.get_cached_value("Company", company, "default_currency")
	value = parse_amount(amount, advance_precision(currency))

	values = {
		"doctype": DOCTYPE,
		"employee": employee,
		"company": company,
		"posting_date": nowdate(),
		"purpose": purpose,
		"advance_amount": value,
		"currency": currency,
		"advance_account": frappe.get_cached_value("Company", company, "default_employee_advance_account"),
		REQUEST_ID_FIELD: request_id or None,
	}

	return create_once(
		employee,
		request_id,
		_existing,
		lambda: frappe.get_doc(dict(values)),
		lambda doc: {"name": doc.name, "status": get_kind("advance").status(doc), "duplicate": False},
		DUPLICATE_SAVEPOINT,
	)


def _existing(employee: str, request_id: str, for_update: bool = False) -> dict | None:
	"""The advance this employee's request id already made, as `create` answers it; None if none.
	`for_update` reads the latest committed row (a locking read), past this transaction's
	snapshot."""
	row = frappe.db.get_value(
		DOCTYPE,
		{REQUEST_ID_FIELD: request_id, "employee": employee},
		["name", "docstatus"],
		as_dict=True,
		for_update=for_update,
	)
	if not row:
		return None
	return {"name": row.name, "status": get_kind("advance").status(row), "duplicate": True}


def unavailable(company: str | None) -> str | None:
	"""PD8: one plain sentence when the company is not set up for advances (no currency, or no
	advance account that is an enabled, Receivable ledger of the company in the company currency),
	else None. HRMS would answer on save with a message full of links. The currency check matters
	because `create` books at exchange rate 1 in the company currency: an account in another
	currency would take the amount as if it were in that currency."""
	if company:
		currency, account = frappe.get_cached_value(
			"Company", company, ["default_currency", "default_employee_advance_account"]
		)
		row = account and frappe.db.get_value(
			"Account",
			account,
			["account_type", "account_currency", "company", "is_group", "disabled"],
			as_dict=True,
		)
		if (
			currency
			and row
			and row.account_type == "Receivable"
			and row.account_currency == currency
			and row.company == company
			and not row.is_group
			and not row.disabled
		):
			return None
	return _("Advances are not set up for your company yet. Contact HR.")
