"""Expense Claim as a request kind (Plan 4).

HRMS routes a claim to its `expense_approver` (a User), which hr_api keeps within the employee's
legitimate expense approvers (PD3, utils.approvers). The approver sets `approval_status` (Draft |
Approved | Rejected, permlevel 1) and submits; submitting an Approved claim posts it to the ledger,
after which HRMS's own `status` follows payment (Unpaid, Paid).

- `status`: a cancelled claim is Cancelled; a decided `approval_status` (submitted, or set in desk
  on a draft) is the status; an undecided draft is Open, or its workflow state. As for Shift
  Requests (Plan 3), a draft whose `approval_status` was already set in desk is not open (the
  re-routing and audit rule, EXPENSE_ROUTING.open_filters): it shows that decision.
- Withdrawing (PD7, kinds.base.WithdrawDeletesDraft) deletes the employee's own open draft, and
  only when the user's own role permissions include delete. The receipts (private Files) and their
  disk files go with it (frappe.delete_doc), and nothing keeps pointing at the claim
  (remove_request_references). A desk delete outside HR is held to the same rule
  (approvers.guard_expense_claim_delete).
- The approver's queue: open claims routed to the user (`expense_approver`), re-checked per row by
  can_decide_expense (routing alone is not trusted, PD3); HR decides any claim it may read
  (hr_may_open) but gets no queue of its own unless it is routed claims.
- Nobody decides their own claim (PD5), approve or reject, whatever HR Settings'
  prevent_self_expense_approval says (HRMS skips its own check on workflow sites).
- Deciding is atomic and full (PD6, kinds.base.atomic_decision): `approval_status`, the reason, the
  save and the submit (which posts the claim to the ledger, and which ERPNext may refuse: no
  payable account, a closed period) hold together or leave a clean Draft. Approving sanctions
  every row in full (partial sanction stays in the desk), except a travel line while the travel
  policy is on, which keeps the policy's sanction (future.hr.travel.claim); rejecting submits too,
  with nothing sanctioned and nothing posted, as HRMS's own app does.
- A claim carrying taxes, allocated advances, "is paid" or a payable account other than the Company
  default (all but the advances only HR or finance can set: approvers.guard_claim_payment_terms;
  approvals.get offers no actions on it, decidable_in_app False) is not decided in
  the app (Plan 4 I1): the approver sees only the expense rows, and the posting would include what
  they never saw. One plain sentence sends it to the desk (check_desk_only).
- Travel policy (switch on, TR-36): a claim with travel lines also shows, additively, its approval
  `levels` [{label, user_name, state}], the current `level_label`, `decide_in_desk` (Builder check 5: a
  claim that settles advances is decided in the desk, and the app's act on it is refused at every level,
  check_app_decision), and per travel line `policy_amount`, `claimed`, `needs_exception`, `reasons`,
  `exception_approved`; a queue row its `claimed` and `policy_amount` totals and `needs_exception`. Any
  other claim, and every claim with the switch off, is answered exactly as before."""

import html

import frappe
from frappe import _
from frappe.model.meta import get_field_precision
from frappe.utils import cint, flt, strip_html

from future.hr.travel.claim import ITEM_FIELD as TRAVEL_ITEM
from future.hr.travel.claim import is_travel_line
from future.hr.travel.policy import enabled as travel_enabled
from future.mobile.kinds.advance import advance_totals, outstanding_advances
from future.mobile.kinds.base import (
	DECIDE_OWN_REQUEST,
	DECISION_STATUSES,
	Kind,
	WithdrawDeletesDraft,
	add_reason,
	apply_workflow_or_reload,
	atomic_decision,
	date_str,
	is_applicant,
	next_state,
	timeline,
	user_ref,
)
from future.mobile.connect.chain import (
	LEVEL_FIELD,
	LEVELS_FIELD,
	TRAIL_FIELD,
	has_stored_levels,
	is_chain_approver,
)
from future.mobile.utils.approvers import (
	EXPENSE_APPROVER_ROLE,
	EXPENSE_APPROVER_TABLE,
	REROUTED_CLAIM_COMMENT,
	approver_decides_expense,
	can_decide_expense,
	department_approver_tables,
	hr_readable,
	is_hr,
	named_on_employee,
)
from future.mobile.utils.receipts import claim_receipts
from future.mobile.utils.session import get_session_employee

DECIDED_STATUSES = ("Approved", "Rejected")
# Stored `approval_status` -> D7 status, for the timeline (a draft set back to Draft is reopened).
TIMELINE_STATUSES = {"Draft": "Open", "Approved": "Approved", "Rejected": "Rejected"}
DETAIL_TABLE = "Expense Claim Detail"
DECIDE_SAVEPOINT = "hr_api_expense_decide"
QUEUE_FIELDS = (
	"name",
	"employee",
	"employee_name",
	"company",
	"expense_approver",
	"posting_date",
	"total_claimed_amount",
	"remark",
	"creation",
	LEVEL_FIELD,
)
# What can_decide_expense needs; enough for the count.
COUNT_FIELDS = ("name", "employee", "expense_approver", LEVEL_FIELD)
# A queue row's shared name cache (kinds.travel.share_names), never sent.
NAMES_KEY = "_names"
# Travel policy (TR-36): what a travel line adds to the claim's detail.
TRAVEL_LINE_FIELDS = (
	TRAVEL_ITEM,
	"custom_policy_amount",
	"custom_needs_exception",
	"custom_policy_reasons",
	"custom_exception_approved",
	"custom_exception_reason",
	"custom_legacy_travel",
)


class ExpenseKind(WithdrawDeletesDraft, Kind):
	key = "expense"
	doctype = "Expense Claim"
	withdraw_fields = ("employee", "docstatus", "approval_status")
	system_comments = frozenset({REROUTED_CLAIM_COMMENT})
	self_decision_message = DECIDE_OWN_REQUEST
	fields = (
		"name",
		"employee",
		"employee_name",
		"company",
		"posting_date",
		"approval_status",
		"status",
		"expense_approver",
		"total_claimed_amount",
		"total_sanctioned_amount",
		"remark",
		"docstatus",
		"creation",
		"owner",
		LEVEL_FIELD,
	)
	summary_fields = (
		"name",
		"company",
		"posting_date",
		"approval_status",
		"status",
		"total_claimed_amount",
		"docstatus",
		"creation",
	)
	summary_order_by = "creation desc"

	# --- reading

	def status(self, row) -> str:
		if row.docstatus == 2:
			return "Cancelled"
		if row.approval_status in DECIDED_STATUSES:
			return row.approval_status
		state_field = self.workflow_state_field()
		if state_field and state_field != "approval_status" and row.get(state_field):
			return row.get(state_field)
		return "Open"

	def status_filters(self, status: str) -> dict:
		return {
			"Open": {"docstatus": 0, "approval_status": "Draft"},
			"Approved": {"docstatus": ("<", 2), "approval_status": "Approved"},
			"Rejected": {"docstatus": ("<", 2), "approval_status": "Rejected"},
			"Cancelled": {"docstatus": 2},
		}[status]

	def timeline_status(self, field: str, old, new) -> str | None:
		"""`approval_status` changes (the approver's decision, or a reset to Draft), and cancelling."""
		if field == "approval_status":
			return TIMELINE_STATUSES.get(new)
		if field == "docstatus" and cint(new) == 2:
			return "Cancelled"
		return None

	def prefetch_summaries(self, rows: list) -> None:
		"""The expense types of every claim on the page, in one query (summary's title and
		item_count), kept on each row as `_types`."""
		names = [r.name for r in rows]
		types = {name: [] for name in names}
		if names:
			for d in frappe.get_all(
				DETAIL_TABLE,
				filters={"parent": ("in", names), "parenttype": self.doctype, "parentfield": "expenses"},
				fields=["parent", "expense_type"],
				order_by="parent asc, idx asc",
			):
				types[d.parent].append(d.expense_type)
		for row in rows:
			row["_types"] = types[row.name]

	def summary(self, row) -> dict:
		types = row.get("_types")
		if types is None:  # a row requests.mine did not prefetch
			types = claim_types(row.name)
		currency, precision = company_money(row.company)
		return {
			"name": row.name,
			"kind": self.key,
			"title": types[0] if types else None,
			"from_date": date_str(row.posting_date),
			"to_date": None,
			"days": None,
			"status": self.status(row),
			"posting_date": date_str(row.posting_date),
			"amount": flt(row.total_claimed_amount, precision),
			"currency": currency,
			"precision": precision,
			"item_count": len(types),
			"payment_status": payment_status(row),
		}

	def detail(self, doc, is_own: bool) -> dict:
		currency, precision = company_money(doc.company)
		travel = travel_enabled()
		items = frappe.get_all(
			DETAIL_TABLE,
			filters={"parent": doc.name, "parenttype": self.doctype, "parentfield": "expenses"},
			fields=[
				"expense_type",
				"expense_date",
				"amount",
				"sanctioned_amount",
				"description",
				*(TRAVEL_LINE_FIELDS if travel else ()),
			],
			order_by="idx asc",
		)
		travel = travel and any(i.get(TRAVEL_ITEM) for i in items)
		result = {
			"name": doc.name,
			"kind": self.key,
			"title": items[0].expense_type if items else None,
			"employee": doc.employee,
			"employee_name": doc.employee_name,
			"from_date": date_str(doc.posting_date),
			"to_date": None,
			"days": None,
			"status": self.status(doc),
			"posting_date": date_str(doc.posting_date),
			"reason": doc.remark or "",
			"approver": user_ref(doc.expense_approver),
			"can_withdraw": self.can_withdraw(doc, is_own),
			"timeline": timeline(self, doc),
			"items": [
				{
					"expense_type": i.expense_type,
					"expense_date": date_str(i.expense_date),
					"amount": flt(i.amount, precision),
					"sanctioned_amount": flt(i.sanctioned_amount, precision),
					"description": plain(i.description),
					**(travel_line(i, precision) if travel else {}),
				}
				for i in items
			],
			"amount": flt(doc.total_claimed_amount, precision),
			"total_claimed_amount": flt(doc.total_claimed_amount, precision),
			"total_sanctioned_amount": flt(doc.total_sanctioned_amount, precision),
			"currency": currency,
			"precision": precision,
			"item_count": len(items),
			"receipts": receipts(doc.name),
			"payment_status": payment_status(doc),
			"remark": doc.remark or "",
		}
		if travel:
			result.update(travel_claim(doc, self.doctype))
		return result

	# --- deciding

	def is_open(self, doc) -> bool:
		"""An undecided draft (EXPENSE_ROUTING.open_filters)."""
		return doc.docstatus == 0 and (doc.approval_status or "Draft") == "Draft"

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		return can_decide_expense(user, doc, cache)

	def has_queue(self, user: str) -> bool:
		"""D9: whom HRMS routes claims to: the Expense Approver role, and named as some Active
		Employee's expense_approver or in a Department's expense approver table (the lookups
		bootstrap shares with is_approver)."""
		return (
			EXPENSE_APPROVER_ROLE in frappe.get_roles(user)
			and (
				named_on_employee(user, "expense_approver")
				or EXPENSE_APPROVER_TABLE in department_approver_tables(user)
			)
		) or is_chain_approver(user)

	def queue(self, user: str) -> list:
		rows = self._queue_rows(user, QUEUE_FIELDS)
		self.prefetch_summaries(rows)  # titles and item counts of the whole queue, one query
		if travel_enabled():
			_prefetch_travel_lines(rows)
		return rows

	def count(self, user: str) -> int:
		return len(self._queue_rows(user, COUNT_FIELDS))

	def _queue_rows(self, user: str, fields) -> list:
		"""Open claims routed to `user` that they may decide, newest first; never the user's own.

		A user who is neither HR nor an Expense Approver can decide nothing (can_decide_expense), so
		they get an empty queue without a query."""
		if not (is_hr(user) or EXPENSE_APPROVER_ROLE in frappe.get_roles(user) or is_chain_approver(user)):
			return []
		filters = {"docstatus": 0, "approval_status": "Draft", "expense_approver": user}
		employee = get_session_employee(required=False)
		if employee:
			filters["employee"] = ("!=", employee)
		workflow_filters = self.workflow_queue_filters(user, open_status="Draft")
		if workflow_filters is None:
			return []
		state_filter = workflow_filters.pop("approval_status", None)
		if state_filter and "Draft" not in state_filter[1]:
			# The state field is approval_status itself: the user needs a transition from Draft,
			# which the filter above already pins.
			return []
		filters.update(workflow_filters)
		fields = list(fields)
		if has_stored_levels(self.doctype):
			fields.append(LEVELS_FIELD)  # a travel claim's own levels (connect.chain.doc_levels)
		rows = frappe.get_all(self.doctype, filters=filters, fields=fields, order_by="creation desc")
		# Routing alone is not trusted (PD3): can_decide_expense per row, with HR's read check for
		# all rows in one query and the cache keeping it to one approver lookup per employee.
		readable = hr_readable(user, self.doctype, [r.name for r in rows])
		cache = {}
		return [r for r in rows if r.name in readable or approver_decides_expense(user, r, cache)]

	def queue_row(self, row) -> dict:
		types = row.get("_types")
		if types is None:
			types = claim_types(row.name)
		currency, precision = company_money(row.company)
		result = {
			"name": row.name,
			"kind": self.key,
			"title": types[0] if types else None,
			"employee_name": row.employee_name,
			"from_date": date_str(row.posting_date),
			"to_date": None,
			"days": None,
			"posting_date": date_str(row.posting_date),
			"reason": row.remark or "",
			"amount": flt(row.total_claimed_amount, precision),
			"currency": currency,
			"precision": precision,
			"item_count": len(types),
		}
		lines = row.get("_travel_lines")
		if lines and any(line.get(TRAVEL_ITEM) for line in lines):
			result.update(
				claimed=flt(row.total_claimed_amount, precision),
				policy_amount=flt(
					sum(
						flt(line.custom_policy_amount) if line.get(TRAVEL_ITEM) else flt(line.amount)
						for line in lines
					),
					precision,
				),
				needs_exception=any(cint(line.custom_needs_exception) for line in lines),
				**travel_claim(row, self.doctype, row.get("_desk_only"), row.get(NAMES_KEY)),
			)
		return result

	def context(self, doc) -> dict:
		"""What the applicant still owes from advances (kinds.advance.outstanding_advances): an
		approver weighs a claim against money already paid out. `advance_balance` sums the advances
		in the claim's company currency only (an advance in another currency is never added into
		it); `advance_balances` has one total per currency, company currency first."""
		currency, precision = company_money(doc.company)
		totals = advance_totals(outstanding_advances(doc.employee), currency)
		own = next((t["total"] for t in totals if t["currency"] == currency), 0)
		return {"advance_balance": flt(own, precision), "currency": currency, "advance_balances": totals}

	def not_decidable_reason(self, doc) -> str | None:
		"""desk_only_reason of the full claim (taxes and advances are child tables)."""
		return desk_only_reason(frappe.get_doc(self.doctype, doc.name))

	def check_app_decision(self, doc) -> None:
		"""Builder check 5 (TR-36): a travel claim that settles advances (or carries taxes or a payment) is
		decided in the desk at every level of its approval, not only at the last (decide). Any other claim
		as before."""
		if not travel_enabled():
			return
		full = frappe.get_doc(self.doctype, doc.name)
		if any(row.get(TRAVEL_ITEM) for row in full.expenses):
			check_desk_only(full)

	def self_decision_blocked(self, doc, decision: str) -> bool:
		"""PD5: nobody decides their own claim, approve or reject."""
		return is_applicant(doc)

	def is_rejection(self, workflow: str, transition) -> bool:
		"""The transition rejects the claim: its state field is approval_status and the next state is
		Rejected, or the next state sets approval_status to Rejected."""
		if frappe.get_cached_doc("Workflow", workflow).workflow_state_field == "approval_status":
			return transition.next_state == "Rejected"
		state = next_state(workflow, transition)
		return bool(state and state.update_field == "approval_status" and state.update_value == "Rejected")

	def decide(self, doc, decision: str, reason: str) -> None:
		"""PD6: set `approval_status` (approving sanctions every row in full; HRMS zeroes them on a
		rejection), add the reason, save, submit, atomically (kinds.base.atomic_decision): the submit
		posts the claim to the ledger and ERPNext may refuse it, and HRMS's "has been Approved" push
		is held back until the decision has held."""
		full = frappe.get_doc(self.doctype, doc.name)
		check_desk_only(full)
		check_payable_account(full)
		with atomic_decision(full, DECIDE_SAVEPOINT):
			full.approval_status = DECISION_STATUSES[decision]
			if decision == "approve":
				for row in full.expenses:
					# A travel line keeps the travel policy's sanction (future.hr.travel.claim).
					if not is_travel_line(row):
						row.sanctioned_amount = row.amount
			# The identity check is the authorisation for this write: approval_status is permlevel 1,
			# and an approver HRMS shared the claim with may hold neither it nor write.
			full.flags.ignore_permissions = True
			full.save(ignore_version=False)  # the Version row feeds the request timeline
			full.flags.ignore_permissions = False
			add_reason(full, decision == "reject", reason)
			full.submit()  # normal permissions: frappe's submit check still runs

	def apply_workflow_action(self, doc, action: str, rejection: bool, reason: str = "") -> None:
		"""The workflow's transition, atomically too: it may submit, and ERPNext may refuse the
		posting. A submit frappe queues in the background decides nothing yet, and tells nobody."""
		check_desk_only(doc)
		check_payable_account(doc)
		with atomic_decision(doc, DECIDE_SAVEPOINT) as outcome:
			outcome.notify = apply_workflow_or_reload(doc, action)
			add_reason(doc, rejection, reason)


def travel_line(line, precision: int) -> dict:
	"""A travel line's policy figures (TR-36); nothing for any other line of a travel claim."""
	if not line.get(TRAVEL_ITEM):
		return {}
	return {
		"travel_item": line.get(TRAVEL_ITEM),
		"claimed": flt(line.amount, precision),
		"policy_amount": flt(line.custom_policy_amount, precision),
		"needs_exception": bool(cint(line.custom_needs_exception)),
		"reasons": [r for r in (line.custom_policy_reasons or "").splitlines() if r.strip()],
		"exception_reason": line.custom_exception_reason or "",
		"exception_approved": bool(cint(line.custom_exception_approved)),
		"legacy": bool(cint(line.custom_legacy_travel)),
	}


def travel_claim(doc, doctype: str, desk_only: bool | None = None, cache: dict | None = None) -> dict:
	"""A travel claim's approval levels, current level label and whether it is decided in the desk
	(`desk_only` when the caller already knows it, as the queue's prefetch does; `cache`: shared names)."""
	from future.mobile.kinds.travel import level_summary

	if desk_only is None:
		desk_only = bool(desk_only_reason(frappe.get_doc(doctype, doc.name)))
	return {**level_summary(doc, doctype, cache), "decide_in_desk": bool(desk_only)}


def _prefetch_travel_lines(rows: list) -> None:
	"""What queue_row adds to the queue's travel claims, in a fixed number of queries whatever the queue's
	length: every claim's lines (`_travel_lines`); for the travel claims their trail, whether they are
	decided in the desk (`_desk_only`: payment fields, taxes, allocated advances) and their approvers' names
	(share_names)."""
	from future.mobile.kinds.travel import share_names

	names = [r.name for r in rows]
	lines = {name: [] for name in names}
	if names:
		for d in frappe.get_all(
			DETAIL_TABLE,
			filters={"parent": ("in", names), "parenttype": "Expense Claim", "parentfield": "expenses"},
			fields=["parent", "amount", TRAVEL_ITEM, "custom_policy_amount", "custom_needs_exception"],
			order_by="parent asc, idx asc",
		):
			lines[d.parent].append(d)
	for row in rows:
		row["_travel_lines"] = lines[row.name]
	travel = [r for r in rows if any(line.get(TRAVEL_ITEM) for line in r["_travel_lines"])]
	if not travel:
		return
	names = [r.name for r in travel]
	claims = {
		c.name: c
		for c in frappe.get_all(
			"Expense Claim",
			filters={"name": ("in", names)},
			fields=["name", "company", "is_paid", "mode_of_payment", "payable_account", TRAIL_FIELD],
		)
	}
	taxed = set(
		frappe.get_all(
			"Expense Taxes and Charges",
			filters={"parent": ("in", names), "parenttype": "Expense Claim", "parentfield": "taxes"},
			pluck="parent",
			distinct=True,
		)
	)
	advanced = set(
		frappe.get_all(
			"Expense Claim Advance",
			filters={
				"parent": ("in", names),
				"parenttype": "Expense Claim",
				"parentfield": "advances",
				"allocated_amount": ("!=", 0),
			},
			pluck="parent",
			distinct=True,
		)
	)
	for row in travel:
		claim = claims[row.name]
		row[TRAIL_FIELD] = claim.get(TRAIL_FIELD)
		row["_desk_only"] = bool(
			_desk_only(
				claim.company,
				row.name in taxed,
				row.name in advanced,
				claim.is_paid,
				claim.mode_of_payment,
				claim.payable_account,
			)
		)
	share_names(travel)


def desk_only_reason(doc) -> str | None:
	"""Plan 4 I1: why the app does not decide this claim (translated), or None. A claim with taxes,
	allocated advances, "is paid", a mode of payment or a payable account other than the Company
	default is decided in the desk, where all of it is shown. (Rejecting one is not safe either: a
	fixed tax still posts, and allocated advances make HRMS refuse the rejection.)"""
	return _desk_only(
		doc.company,
		bool(doc.get("taxes")),
		any(flt(a.allocated_amount) for a in doc.get("advances") or []),
		doc.get("is_paid"),
		doc.get("mode_of_payment"),
		doc.get("payable_account"),
	)


def _desk_only(company, taxes: bool, advances: bool, is_paid, mode_of_payment, payable_account) -> str | None:
	"""desk_only_reason from the claim's values (the queue's prefetch has them without the documents)."""
	default_payable = company and frappe.get_cached_value(
		"Company", company, "default_expense_claim_payable_account"
	)
	if (
		taxes
		or advances
		or cint(is_paid)
		or mode_of_payment
		or (payable_account and payable_account != default_payable)
	):
		return _("This claim has taxes, advances or a payment set. Decide it in the desk.")
	return None


def check_desk_only(doc) -> None:
	"""desk_only_reason as a refusal, before anything is written, for approve and reject alike."""
	reason = desk_only_reason(doc)
	if reason:
		frappe.throw(reason)


def check_payable_account(doc) -> None:
	"""PD8 at decision time: a claim that is not paid on the spot books to a payable account (the
	claim's, else the Company default it is fetched from). With neither, ERPNext would refuse the
	submit with a bare "Account is required"; one plain sentence instead, before anything is
	written, for approve and reject alike."""
	if cint(doc.get("is_paid")) or doc.get("payable_account"):
		return
	if doc.company and frappe.db.get_value("Company", doc.company, "default_expense_claim_payable_account"):
		return
	frappe.throw(_("Expense claims are not set up for your company yet. Contact HR."))


def company_money(company: str | None) -> tuple[str | None, int]:
	"""(the company's currency, its precision): claims and advances are in the company currency,
	at the precision frappe uses for that currency (3 for OMR)."""
	currency = company and frappe.get_cached_value("Company", company, "default_currency")
	df = frappe.get_meta("Expense Claim").get_field("total_claimed_amount")
	return currency, cint(get_field_precision(df, currency=currency))


def claim_types(name: str) -> list[str]:
	"""The expense types of a claim's rows, in order."""
	return frappe.get_all(
		DETAIL_TABLE,
		filters={"parent": name, "parenttype": "Expense Claim", "parentfield": "expenses"},
		pluck="expense_type",
		order_by="idx asc",
	)


def receipts(name: str) -> list[dict]:
	"""The claim's receipts (utils.receipts.claim_receipts: what the app's create stored, not every
	attachment), oldest first: [{file, file_name, file_size}] (`file` is what expense.receipt takes)."""
	return [
		{"file": f.name, "file_name": f.file_name, "file_size": cint(f.file_size)}
		for f in claim_receipts(name, ("name", "file_name", "file_size"))
	]


def payment_status(row) -> str | None:
	"""HRMS's `status` (Unpaid, Paid) once a claim is submitted and Approved; None otherwise."""
	if row.docstatus == 1 and row.approval_status == "Approved":
		return row.status
	return None


def plain(text: str | None) -> str:
	"""A Text Editor value as plain text (tags dropped, entities decoded)."""
	return html.unescape(strip_html(text or "")).strip()
