"""Compensatory Leave Request as a request kind.

HRMS gives a Compensatory Leave Request no approver and no status: its state is docstatus alone.
Like an Attendance Request it is routed by the approval chain (connect.chain), and:
- approving submits it, which is when HRMS grants the comp-off allocation;
- a rejection is the chain's `custom_rejected` flag on the draft (HRMS has no reject);
- who may decide, and how, is the chain's (chain.can_act, chain.decide) for a request in the chain;
  a request outside the chain is HR's to decide (an HR role and frappe's read on it).

Its D7 status is Open while undecided (connect.compoff's "Pending")."""

import frappe
from frappe import _
from frappe.utils import cint, date_diff, getdate

from future.mobile.connect import chain
from future.mobile.connect.compoff import _status as request_status
from future.mobile.kinds.base import (
	DECIDE_OWN_REQUEST,
	Kind,
	date_str,
	is_applicant,
	timeline,
)
from future.mobile.utils.approvers import hr_may_open, is_hr
from future.mobile.utils.session import get_session_employee

REJECTED_FIELD = chain.CLR_REJECTED_FIELD
DOCSTATUS_STATUSES = {1: "Approved", 2: "Cancelled"}
QUEUE_FIELDS = (
	"name",
	"employee",
	"employee_name",
	"reason",
	"work_from_date",
	"work_end_date",
	"half_day",
	"creation",
)
# The most rows HR's queue lists (newest first); `count` still counts every one.
QUEUE_LIMIT = 100


class CompOffKind(Kind):
	key = "compoff"
	doctype = "Compensatory Leave Request"
	system_comments = frozenset({chain.REJECTED_COMMENT})
	self_decision_message = DECIDE_OWN_REQUEST
	fields = (
		"name",
		"employee",
		"employee_name",
		"leave_type",
		"reason",
		"work_from_date",
		"work_end_date",
		"half_day",
		"half_day_date",
		REJECTED_FIELD,
		"docstatus",
		"creation",
		"owner",
		chain.LEVEL_FIELD,
		chain.CURRENT_APPROVER_FIELD,
	)
	summary_fields = (
		"name",
		"reason",
		"work_from_date",
		"work_end_date",
		"half_day",
		"docstatus",
		REJECTED_FIELD,
		"creation",
	)

	# --- reading

	def status(self, row) -> str:
		status = request_status(row)
		return "Open" if status == "Pending" else status

	def status_filters(self, status: str) -> dict:
		return {
			"Open": {"docstatus": 0, REJECTED_FIELD: 0},
			"Rejected": {"docstatus": 0, REJECTED_FIELD: 1},
			"Approved": {"docstatus": 1},
			"Cancelled": {"docstatus": 2},
		}[status]

	def timeline_status(self, field: str, old, new) -> str | None:
		"""No status field: submitting is approving and cancelling is cancelling."""
		if field == "docstatus":
			return DOCSTATUS_STATUSES.get(cint(new))
		return None

	def _days(self, row) -> float:
		if cint(row.half_day):
			return 0.5
		return date_diff(row.work_end_date, row.work_from_date) + 1

	def summary(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"title": row.reason,
			"from_date": date_str(row.work_from_date),
			"to_date": date_str(row.work_end_date),
			"days": self._days(row),
			"status": self.status(row),
			"posting_date": date_str(getdate(row.creation)),
		}

	def detail(self, doc, is_own: bool) -> dict:
		return {
			"name": doc.name,
			"kind": self.key,
			"title": doc.reason,
			"employee": doc.employee,
			"employee_name": doc.employee_name,
			"leave_type": doc.leave_type,
			"from_date": date_str(doc.work_from_date),
			"to_date": date_str(doc.work_end_date),
			"half_day": bool(cint(doc.half_day)),
			"half_day_date": date_str(doc.half_day_date),
			"days": self._days(doc),
			"status": self.status(doc),
			"posting_date": date_str(getdate(doc.creation)),
			"reason": doc.reason or "",
			"approver": None,
			"can_withdraw": False,
			"timeline": timeline(self, doc),
		}

	# --- deciding

	def is_open(self, doc) -> bool:
		return doc.docstatus == 0 and not cint(doc.get(REJECTED_FIELD))

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		"""A request in the chain: its current level's approver, or HR Manager / System Manager on
		their behalf (chain.can_act). Any other: an HR role with frappe's read on it."""
		if chain.is_chain_doc(doc, self.doctype):
			return chain.can_act(user, doc, self.doctype)
		return hr_may_open(user, self.doctype, doc)

	def has_queue(self, user: str) -> bool:
		return is_hr(user) or chain.is_chain_approver(user)

	def queue(self, user: str) -> list:
		filters = self._queue_filters(user)
		if filters is None:
			return []
		if not is_hr(user):
			return self._chain_rows(user, filters, list(QUEUE_FIELDS), QUEUE_LIMIT)
		return frappe.get_list(
			self.doctype,
			filters=filters,
			or_filters=self._chain_or_filters(user),
			fields=list(QUEUE_FIELDS),
			order_by="creation desc",
			limit_page_length=QUEUE_LIMIT,
			user=user,
		)

	def count(self, user: str) -> int:
		filters = self._queue_filters(user)
		if filters is None:
			return 0
		if not is_hr(user):
			return len(self._chain_rows(user, filters, ["name", "employee"], 0))
		return len(
			frappe.get_list(
				self.doctype,
				filters=filters,
				or_filters=self._chain_or_filters(user),
				pluck="name",
				limit_page_length=0,
				user=user,
			)
		)

	def _queue_filters(self, user: str) -> dict | None:
		"""As the attendance queue: a chain approver outside HR gets the requests routed to them; HR
		gets the open requests of other employees (and, below, those outside the chain or at their
		own level). None: nobody else has a queue."""
		if not is_hr(user):
			if not chain.is_chain_approver(user):
				return None
			return {"docstatus": 0, REJECTED_FIELD: 0, chain.CURRENT_APPROVER_FIELD: user}
		filters = {"docstatus": 0, REJECTED_FIELD: 0}
		employee = get_session_employee(required=False)
		if employee:
			filters["employee"] = ("!=", employee)
		return filters

	def _chain_rows(self, user: str, filters: dict, fields: list, limit: int) -> list:
		rows = frappe.get_all(
			self.doctype,
			filters=filters,
			fields=list({*fields, "employee", chain.CURRENT_APPROVER_FIELD, chain.LEVEL_FIELD}),
			order_by="creation desc",
			limit_page_length=0,
		)
		rows = [r for r in rows if chain.is_current_approver(user, r, self.doctype)]
		return rows[:limit] if limit else rows

	def _chain_or_filters(self, user: str) -> list:
		return [[chain.LEVEL_FIELD, "=", 0], [chain.CURRENT_APPROVER_FIELD, "=", user]]

	def queue_row(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"title": row.reason,
			"employee_name": row.employee_name,
			"from_date": date_str(row.work_from_date),
			"to_date": date_str(row.work_end_date),
			"days": self._days(row),
			"posting_date": date_str(getdate(row.creation)),
			"reason": row.reason or "",
		}

	def self_decision_blocked(self, doc, decision: str) -> bool:
		return is_applicant(doc)

	def decide(self, doc, decision: str, reason: str) -> None:
		"""Approve submits (HRMS grants the comp-off), reject sets the flag: the chain's own
		decision (chain._decide_comp_off), which tells the employee."""
		chain._decide_comp_off(
			frappe.get_doc(self.doctype, doc.name), "Approve" if decision == "approve" else "Reject", reason
		)

	# --- withdrawing

	def can_withdraw(self, doc, is_own: bool) -> bool:
		return False

	def withdraw(self, name: str, employee: str) -> dict:
		frappe.throw(_("A comp-off request cannot be withdrawn here. Ask your approver to reject it."))
