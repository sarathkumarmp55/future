"""Employee Advance as a request kind (Plan 4).

HRMS gives Employee Advance no approver and no approval status: an Expense Approver or a finance
user submits it in the desk, and it is then paid from the ledger (HRMS's own `status` follows:
Unpaid, Paid, Claimed, Returned ...). hr_api does not invent routing for it (PD4), so advances never
reach Approvals: `has_queue` and `can_decide` are always False, and only the employee opens their
own advances in the app.

- `status`: a draft is Open, a submitted advance Approved, a cancelled one Cancelled (there is no
  rejection). `payment_status` is HRMS's `status` once it is submitted.
- Withdrawing (PD7, kinds.base.WithdrawDeletesDraft) deletes the employee's own draft, and only
  when the user's own role permissions include delete. A desk delete outside HR is held to the same
  rule (approvers.guard_employee_advance_delete)."""

import frappe
from frappe.model.meta import get_field_precision
from frappe.utils import cint, flt

from future.mobile.kinds.base import Kind, WithdrawDeletesDraft, date_str, timeline

DOCTYPE = "Employee Advance"
TITLE_LENGTH = 60
# docstatus -> D7 status (also what a Version `changed` docstatus entry moved the advance to).
DOCSTATUS_STATUSES = {0: "Open", 1: "Approved", 2: "Cancelled"}


class AdvanceKind(WithdrawDeletesDraft, Kind):
	key = "advance"
	doctype = DOCTYPE
	fields = (
		"name",
		"employee",
		"employee_name",
		"company",
		"posting_date",
		"purpose",
		"status",
		"currency",
		"advance_amount",
		"paid_amount",
		"claimed_amount",
		"return_amount",
		"docstatus",
		"creation",
		"owner",
	)
	summary_fields = (
		"name",
		"posting_date",
		"purpose",
		"status",
		"currency",
		"advance_amount",
		"docstatus",
		"creation",
	)
	summary_order_by = "creation desc"

	# --- reading

	def status(self, row) -> str:
		return DOCSTATUS_STATUSES.get(cint(row.docstatus), "Open")

	def status_filters(self, status: str) -> dict:
		return {
			"Open": {"docstatus": 0},
			"Approved": {"docstatus": 1},
			"Rejected": {"docstatus": ("<", 0)},  # an advance is never rejected
			"Cancelled": {"docstatus": 2},
		}[status]

	def timeline_status(self, field: str, old, new) -> str | None:
		"""No approval field: submitting is approving and cancelling is cancelling."""
		if field == "docstatus" and cint(new) in (1, 2):
			return DOCSTATUS_STATUSES[cint(new)]
		return None

	def summary(self, row) -> dict:
		precision = advance_precision(row.currency)
		return {
			"name": row.name,
			"kind": self.key,
			"title": (row.purpose or "")[:TITLE_LENGTH],
			"from_date": date_str(row.posting_date),
			"to_date": None,
			"days": None,
			"status": self.status(row),
			"posting_date": date_str(row.posting_date),
			"amount": flt(row.advance_amount, precision),
			"currency": row.currency,
			"precision": precision,
			"payment_status": payment_status(row),
		}

	def detail(self, doc, is_own: bool) -> dict:
		precision = advance_precision(doc.currency)
		return {
			"name": doc.name,
			"kind": self.key,
			"title": (doc.purpose or "")[:TITLE_LENGTH],
			"employee": doc.employee,
			"employee_name": doc.employee_name,
			"from_date": date_str(doc.posting_date),
			"to_date": None,
			"days": None,
			"status": self.status(doc),
			"posting_date": date_str(doc.posting_date),
			"reason": doc.purpose or "",
			"approver": None,
			"can_withdraw": self.can_withdraw(doc, is_own),
			"timeline": timeline(self, doc),
			"purpose": doc.purpose or "",
			"amount": flt(doc.advance_amount, precision),
			"advance_amount": flt(doc.advance_amount, precision),
			"paid_amount": flt(doc.paid_amount, precision),
			"claimed_amount": flt(doc.claimed_amount, precision),
			"return_amount": flt(doc.return_amount, precision),
			"currency": doc.currency,
			"precision": precision,
			"payment_status": payment_status(doc),
		}

	# --- deciding: never in the app (PD4)

	def is_open(self, doc) -> bool:
		return doc.docstatus == 0

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		return False

	def has_queue(self, user: str) -> bool:
		return False

	def queue(self, user: str) -> list:
		return []

	def count(self, user: str) -> int:
		return 0

	def self_decision_blocked(self, doc, decision: str) -> bool:
		return True


def advance_precision(currency: str | None) -> int:
	"""frappe's precision for an advance amount (3 for OMR where the number format says so)."""
	df = frappe.get_meta(DOCTYPE).get_field("advance_amount")
	return cint(get_field_precision(df, currency=currency))


def payment_status(row) -> str | None:
	"""HRMS's `status` (Unpaid, Paid, Claimed, Returned ...) once the advance is submitted."""
	return row.status if row.docstatus == 1 else None


def outstanding_advances(employee: str | None) -> list:
	"""`employee`'s advances with money still to settle, newest first: HRMS's own
	get_employee_advance_balance query (submitted, Paid or Unpaid, something paid; balance = paid
	less claimed and returned), for a given employee. HRMS's function reads the employee from the
	session, so it cannot answer for a claim's applicant (ExpenseKind.context); advance.balance and
	the approver's context read the same rows."""
	if not employee:
		return []
	advance = frappe.qb.DocType(DOCTYPE)
	return (
		frappe.qb.from_(advance)
		.select(
			advance.name,
			advance.employee,
			advance.status,
			advance.purpose,
			advance.advance_amount,
			advance.paid_amount,
			(advance.paid_amount - (advance.claimed_amount + advance.return_amount)).as_("balance_amount"),
			advance.posting_date,
			advance.currency,
		)
		.where(
			(advance.docstatus == 1)
			& (advance.paid_amount != 0)
			& (advance.employee == employee)
			& (advance.status.isin(["Paid", "Unpaid"]))
		)
		.orderby(advance.posting_date, order=frappe.qb.desc)
		.orderby(advance.creation, order=frappe.qb.desc)
	).run(as_dict=True)


def advance_totals(rows, company_currency: str | None) -> list[dict]:
	"""The outstanding balance of `rows` (outstanding_advances) per currency, company currency first,
	then by currency: [{currency, precision, total}]. Amounts in different currencies are never
	added together (an advance made in the desk may be in another currency)."""
	sums: dict[str, float] = {}
	for r in rows:
		currency = r.currency or company_currency or ""
		sums[currency] = sums.get(currency, 0) + flt(r.balance_amount)
	order = sorted(sums, key=lambda c: (c != company_currency, c))
	return [
		{
			"currency": c or None,
			"precision": advance_precision(c or None),
			"total": flt(sums[c], advance_precision(c or None)),
		}
		for c in order
	]
