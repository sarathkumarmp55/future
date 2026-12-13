"""Shift Request as a request kind.

HRMS routes a Shift Request to its `approver` (a User), which ShiftRequest.validate_approver keeps
within Employee.shift_request_approver and the shift approvers of the employee's own department
(Plan 3 D4). Its `status` (Draft | Approved | Rejected) is set by the approver, who then submits;
submitting an Approved request creates the Shift Assignment. So:
- the approver or HR decides (`can_decide` is can_decide_shift); `status` is permlevel 0, and the
  Shift Request validate hook keeps it the approver's (validate_shift_request_status, D5);
- nobody decides their own request (D6);
- there is no withdraw (D3): the Employee role has no delete or cancel, and `status` has no
  Cancelled option. The employee asks the approver to reject it instead, which frees the dates.

A request is open (decidable, queued, counted, "Open") only while it is a draft with `status`
Draft: the same rule re-routing and the routing audit use (SHIFT_ROUTING.open_filters). A draft
whose `status` was already set in desk (Approved or Rejected, not submitted) is not open; it shows
that status, as HRMS does (and HRMS has already told the employee so).

Deciding is atomic (D14): the status write and the submit (where HRMS creates the Shift
Assignment, and may refuse) succeed or fail together.

A rejected request frees its dates (free_rejected_dates): the employee can request them again."""

import frappe
from frappe import _
from frappe.utils import cint, get_time, getdate, nowdate

from future.mobile.kinds.base import (
	DECIDE_OWN_REQUEST,
	DECISION_STATUSES,
	Kind,
	add_reason,
	apply_workflow_or_reload,
	atomic_decision,
	date_str,
	is_applicant,
	timeline,
	user_ref,
)
from future.mobile.utils.approvers import (
	SHIFT_REROUTED_COMMENT,
	approver_decides_shift,
	can_decide_shift,
	hr_readable,
	is_shift_approver,
)
from future.mobile.utils.session import get_session_employee

# Stored `status` -> D7 status, for the timeline (a draft set back to Draft is reopened).
TIMELINE_STATUSES = {"Draft": "Open", "Approved": "Approved", "Rejected": "Rejected"}
DECIDED_STATUSES = ("Approved", "Rejected")
DECIDE_SAVEPOINT = "hr_api_shift_decide"
QUEUE_FIELDS = (
	"name",
	"employee",
	"employee_name",
	"shift_type",
	"from_date",
	"to_date",
	"approver",
	"creation",
)
# What can_decide_shift needs; enough for the count.
COUNT_FIELDS = ("name", "employee", "approver")


class ShiftKind(Kind):
	key = "shift"
	doctype = "Shift Request"
	system_comments = frozenset({SHIFT_REROUTED_COMMENT})
	self_decision_message = DECIDE_OWN_REQUEST
	fields = (
		"name",
		"employee",
		"employee_name",
		"shift_type",
		"from_date",
		"to_date",
		"status",
		"approver",
		"docstatus",
		"creation",
		"owner",
	)
	summary_fields = ("name", "shift_type", "from_date", "to_date", "status", "docstatus", "creation")
	summary_order_by = "creation desc"

	# --- reading

	def status(self, row) -> str:
		"""D7: cancelled is Cancelled; otherwise a decided `status` (Approved or Rejected: submitted,
		or set in desk on a draft) is the status; an open draft is Open, or its workflow state when
		a workflow with its own state field is active."""
		if row.docstatus == 2:
			return "Cancelled"
		if row.status in DECIDED_STATUSES:
			return row.status
		state_field = self.workflow_state_field()
		if state_field and state_field != "status" and row.get(state_field):
			return row.get(state_field)
		return "Open"

	def status_filters(self, status: str) -> dict:
		return {
			"Open": {"docstatus": 0, "status": "Draft"},
			"Approved": {"docstatus": ("<", 2), "status": "Approved"},
			"Rejected": {"docstatus": ("<", 2), "status": "Rejected"},
			"Cancelled": {"docstatus": 2},
		}[status]

	def timeline_status(self, field: str, old, new) -> str | None:
		"""`status` changes (the approver's decision, or a reset to Draft), and cancelling (HRMS's
		`status` has no Cancelled)."""
		if field == "status":
			return TIMELINE_STATUSES.get(new)
		if field == "docstatus" and cint(new) == 2:
			return "Cancelled"
		return None

	def summary(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"title": row.shift_type,
			"from_date": date_str(row.from_date),
			"to_date": date_str(row.to_date),
			"days": None,
			"status": self.status(row),
			"posting_date": date_str(getdate(row.creation)),
		}

	def detail(self, doc, is_own: bool) -> dict:
		timing = shift_timing(doc.shift_type) or {}
		return {
			"name": doc.name,
			"kind": self.key,
			"title": doc.shift_type,
			"employee": doc.employee,
			"employee_name": doc.employee_name,
			"shift_type": doc.shift_type,
			"shift_start": timing.get("start"),
			"shift_end": timing.get("end"),
			"from_date": date_str(doc.from_date),
			"to_date": date_str(doc.to_date),
			"days": None,
			"status": self.status(doc),
			"posting_date": date_str(getdate(doc.creation)),
			"reason": "",
			"approver": user_ref(doc.approver),
			"can_withdraw": self.can_withdraw(doc, is_own),
			"timeline": timeline(self, doc),
		}

	# --- deciding

	def is_open(self, doc) -> bool:
		"""A draft whose `status` is still Draft (see the module docstring)."""
		return doc.docstatus == 0 and doc.status == "Draft"

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		return can_decide_shift(user, doc, cache)

	def has_queue(self, user: str) -> bool:
		"""D9: whom HRMS routes shift requests to (is_shift_approver). Not HR as such: HR may open
		and decide any shift request, but none is routed to HR's queue unless HR is the approver."""
		return is_shift_approver(user)

	def queue(self, user: str) -> list:
		return self._queue_rows(user, QUEUE_FIELDS)

	def count(self, user: str) -> int:
		return len(self._queue_rows(user, COUNT_FIELDS))

	def _queue_rows(self, user: str, fields) -> list:
		"""Open drafts routed to `user` that they may decide, newest first."""
		filters = {"docstatus": 0, "status": "Draft", "approver": user}
		employee = get_session_employee(required=False)
		if employee:
			filters["employee"] = ("!=", employee)
		workflow_filters = self.workflow_queue_filters(user, open_status="Draft")
		if workflow_filters is None:
			return []
		filters.update(workflow_filters)
		rows = frappe.get_all(self.doctype, filters=filters, fields=list(fields), order_by="creation desc")
		# Routing alone is not trusted (D4): can_decide_shift per row, with HR's read check for all
		# rows in one query and the cache keeping it to one approver lookup per employee.
		readable = hr_readable(user, self.doctype, [r.name for r in rows])
		cache = {}
		return [r for r in rows if r.name in readable or approver_decides_shift(user, r, cache)]

	def queue_row(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"title": row.shift_type,
			"employee_name": row.employee_name,
			"shift_type": row.shift_type,
			"from_date": date_str(row.from_date),
			"to_date": date_str(row.to_date),
			"days": None,
			"posting_date": date_str(getdate(row.creation)),
			"reason": "",
		}

	def context(self, doc) -> dict:
		"""The shift the employee works today, to compare with the requested one."""
		return {"current_shift": current_shift(doc.employee)}

	def self_decision_blocked(self, doc, decision: str) -> bool:
		"""D6: nobody decides their own shift request, approve or reject."""
		return is_applicant(doc)

	def decide(self, doc, decision: str, reason: str) -> None:
		"""Set `status` and submit, as HRMS's own approver flow does, atomically (D14, see
		kinds.base.atomic_decision). A rejected request of the same employee does not block the
		dates (free_rejected_dates)."""
		full = frappe.get_doc(self.doctype, doc.name)
		free_rejected_dates(full)
		with atomic_decision(full, DECIDE_SAVEPOINT):
			full.status = DECISION_STATUSES[decision]
			# The identity check is the authorisation for this one field write (an approver HRMS
			# shared the draft with holds read and submit, not write).
			full.flags.ignore_permissions = True
			full.save(ignore_version=False)  # the Version row feeds the request timeline
			full.flags.ignore_permissions = False
			add_reason(full, decision == "reject", reason)
			full.submit()  # normal permissions: frappe's submit check still runs

	def apply_workflow_action(self, doc, action: str, rejection: bool, reason: str = "") -> None:
		"""The workflow's transition, atomically too: it may submit, and HRMS may refuse that. A
		submit frappe queues in the background decides nothing yet, and tells nobody."""
		free_rejected_dates(doc)
		with atomic_decision(doc, DECIDE_SAVEPOINT) as outcome:
			outcome.notify = apply_workflow_or_reload(doc, action)
			add_reason(doc, rejection, reason)

	# --- withdrawing

	def can_withdraw(self, doc, is_own: bool) -> bool:
		return False

	def withdraw(self, name: str, employee: str) -> dict:
		frappe.throw(_("A shift request cannot be withdrawn. Ask your approver to reject it."))


def free_rejected_dates(doc) -> None:
	"""Let a rejected Shift Request free its dates on this Document's next save or submit, as a
	rejected leave application does (I1).

	HRMS's overlap check (ShiftRequest.validate_overlapping_shift_requests) counts every request
	that is not cancelled, whatever its `status`: once rejected (submitted, status Rejected) a
	request would block its dates for good, since the Employee role cannot cancel it. So on this
	Document HRMS's get_overlapping_dates is replaced by the same query that also leaves out
	requests whose status is Rejected; the rest of HRMS's check, its timing comparison and its
	message (OverlappingShiftRequestError, translated) are unchanged. hr_api applies it wherever it
	saves a Shift Request that HRMS validates: creating one, and deciding one (the approving save
	and submit validate again). A rejected request itself keeps its status and shows Rejected."""

	def get_overlapping_dates():
		if not doc.name:
			doc.name = "New Shift Request"
		shift = frappe.qb.DocType("Shift Request")
		query = (
			frappe.qb.from_(shift)
			.select(shift.name, shift.shift_type)
			.where(
				(shift.employee == doc.employee)
				& (shift.docstatus < 2)
				& (shift.status.isnull() | (shift.status != "Rejected"))
				& (shift.name != doc.name)
				& ((shift.to_date >= doc.from_date) | (shift.to_date.isnull()))
			)
		)
		if doc.to_date:
			query = query.where(shift.from_date <= doc.to_date)
		return query.run(as_dict=True)

	doc.get_overlapping_dates = get_overlapping_dates


def hhmm(value) -> str | None:
	"""A Time value (a timedelta from the database) as "HH:MM"."""
	if value is None or value == "":
		return None
	return get_time(value).strftime("%H:%M")


def shift_timing(shift_type: str | None) -> dict | None:
	"""{"name", "start", "end"} of a Shift Type; None when there is no such type."""
	row = shift_type and frappe.db.get_value(
		"Shift Type", shift_type, ["name", "start_time", "end_time"], as_dict=True
	)
	if not row:
		return None
	return {"name": row.name, "start": hhmm(row.start_time), "end": hhmm(row.end_time)}


def current_shift(employee: str) -> dict | None:
	"""The shift `employee` works today: their Active, submitted Shift Assignment covering today
	with the latest start date (open-ended ones included), else their default shift; None when
	neither exists. {"name", "start", "end"}."""
	today = getdate(nowdate())
	assignment = frappe.qb.DocType("Shift Assignment")
	rows = (
		frappe.qb.from_(assignment)
		.select(assignment.shift_type)
		.where(
			(assignment.employee == employee)
			& (assignment.docstatus == 1)
			& (assignment.status == "Active")
			& (assignment.start_date <= today)
			& ((assignment.end_date >= today) | assignment.end_date.isnull())
		)
		.orderby(assignment.start_date, order=frappe.qb.desc)
		.orderby(assignment.creation, order=frappe.qb.desc)
		.limit(1)
	).run(pluck=True)
	shift_type = rows[0] if rows else frappe.db.get_value("Employee", employee, "default_shift")
	return shift_timing(shift_type)
