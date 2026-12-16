"""Leave Application as a request kind.

HRMS has no per-document approver check: any Leave Approver may approve anything shared with or
visible to them, and HRMS shares each application (with submit) with whoever its `leave_approver`
field names, a field the employee can edit. So `can_decide` (can_decide_leave) is the effective
gate: HR User / HR Manager, or a user with the Leave Approver role who is one of the employee's
legitimate approvers (future.mobile.utils.approvers) on a request routed to one of them.

A request is decidable only while its status is Open, whatever its workflow state: withdrawing
sets status Cancelled and leaves a separate workflow state field as it was."""

import frappe
from frappe import _
from frappe.utils import flt
from hrms.hr.doctype.leave_application.leave_application import get_leave_balance_on

from future.hr.consultant import policy
from future.mobile.connect import codes
from future.mobile.connect.chain import LEVEL_FIELD, is_chain_approver
from future.mobile.kinds.base import (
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
	LEAVE_APPROVER_ROLE,
	REROUTED_COMMENT,
	approver_decides_leave,
	can_decide_leave,
	employees_approved_by,
	hr_readable,
	is_hr,
)
from future.mobile.utils.session import get_session_employee

WITHDRAWN_COMMENT = "Withdrawn by employee"
OVERLAP_STATUSES = ("Open", "Approved")
DECIDE_SAVEPOINT = "hr_api_leave_decide"
QUEUE_FIELDS = (
	"name",
	"employee",
	"employee_name",
	"leave_approver",
	"leave_type",
	"from_date",
	"to_date",
	"total_leave_days",
	"posting_date",
	"description",
	LEVEL_FIELD,
)
# What can_decide_leave needs; enough for the count.
COUNT_FIELDS = ("name", "employee", "leave_approver", LEVEL_FIELD)


class LeaveKind(Kind):
	key = "leave"
	doctype = "Leave Application"
	system_comments = frozenset({WITHDRAWN_COMMENT, REROUTED_COMMENT})
	fields = (
		"name",
		"employee",
		"employee_name",
		"leave_type",
		"from_date",
		"to_date",
		"half_day",
		"half_day_date",
		"total_leave_days",
		"status",
		"docstatus",
		"posting_date",
		"description",
		"leave_approver",
		"creation",
		"owner",
		LEVEL_FIELD,
	)
	summary_fields = (
		"name",
		"leave_type",
		"from_date",
		"to_date",
		"total_leave_days",
		"status",
		"posting_date",
	)
	summary_order_by = "posting_date desc, creation desc"

	# --- reading

	def summary(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"title": codes.label_for(row.leave_type),
			"from_date": date_str(row.from_date),
			"to_date": date_str(row.to_date),
			"days": flt(row.total_leave_days),
			"status": self.status(row),
			"posting_date": date_str(row.posting_date),
		}

	def detail(self, doc, is_own: bool) -> dict:
		return {
			"name": doc.name,
			"kind": self.key,
			"title": codes.label_for(doc.leave_type),
			"employee": doc.employee,
			"employee_name": doc.employee_name,
			"leave_type": doc.leave_type,
			"from_date": date_str(doc.from_date),
			"to_date": date_str(doc.to_date),
			"half_day": bool(doc.half_day),
			"half_day_date": date_str(doc.half_day_date),
			"days": flt(doc.total_leave_days),
			"status": self.status(doc),
			"posting_date": date_str(doc.posting_date),
			"reason": doc.description or "",
			"approver": user_ref(doc.leave_approver),
			"can_withdraw": self.can_withdraw(doc, is_own),
			"timeline": timeline(self, doc),
		}

	# --- deciding

	def is_open(self, doc) -> bool:
		return doc.docstatus == 0 and doc.status == "Open"

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		return can_decide_leave(user, doc, cache)

	def has_queue(self, user: str) -> bool:
		"""D9: the Leave Approver role, which HRMS grants to whoever an Employee routes leave to, or a
		level of some employee's approval chain (connect.chain)."""
		return LEAVE_APPROVER_ROLE in frappe.get_roles(user) or is_chain_approver(user)

	def queue(self, user: str) -> list:
		return self._queue_rows(user, QUEUE_FIELDS)

	def count(self, user: str) -> int:
		return len(self._queue_rows(user, COUNT_FIELDS))

	def _queue_rows(self, user: str, fields) -> list:
		"""Open drafts routed to `user` that they may decide, newest first. The queue is the
		approver's own: HR roles see only requests routed to them here, though they may open and
		decide any request.

		A user who is neither HR nor a Leave Approver can decide nothing (can_decide_leave), so they
		get an empty queue without a query (bootstrap counts the queue for every user)."""
		if not (is_hr(user) or LEAVE_APPROVER_ROLE in frappe.get_roles(user) or is_chain_approver(user)):
			return []
		# Status Open in every case: a withdrawn draft keeps a separate workflow state as it was.
		filters = {"docstatus": 0, "leave_approver": user, "status": "Open"}
		employee = get_session_employee(required=False)
		if employee:
			filters["employee"] = ("!=", employee)

		workflow_filters = self.workflow_queue_filters(user, open_status="Open")
		if workflow_filters is None:
			return []
		filters.update(workflow_filters)
		rows = frappe.get_all(
			self.doctype,
			filters=filters,
			fields=list(fields),
			order_by="posting_date desc, creation desc",
		)
		# Routing alone is not trusted (the employee can edit leave_approver): can_decide_leave per
		# row, with HR's read check for all rows in one query and the cache keeping it to one
		# approver lookup per employee.
		readable = hr_readable(user, self.doctype, [r.name for r in rows])
		cache = {}
		return [r for r in rows if r.name in readable or approver_decides_leave(user, r, cache)]

	def queue_row(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"title": codes.label_for(row.leave_type),
			"employee_name": row.employee_name,
			"leave_type": row.leave_type,
			"from_date": date_str(row.from_date),
			"to_date": date_str(row.to_date),
			"days": flt(row.total_leave_days),
			"posting_date": date_str(row.posting_date),
			"reason": row.description or "",
		}

	def context(self, doc) -> dict:
		return {"employee_balance": _employee_balance(doc), "team_overlaps": self._team_overlaps(doc)}

	def self_decision_blocked(self, doc, decision: str) -> bool:
		"""As HRMS: with prevent_self_leave_approval on, nobody approves their own leave (rejecting
		it is still allowed)."""
		return (
			decision != "reject"
			and bool(frappe.db.get_single_value("HR Settings", "prevent_self_leave_approval"))
			and is_applicant(doc)
		)

	def decide(self, doc, decision: str, reason: str) -> None:
		"""Set the permlevel-1 status, then submit with the approver's own permissions, atomically
		(kinds.base.atomic_decision): HRMS may still refuse the submit (on_submit: back-dated after a
		carry-forward, updating attendance), and its "has been Approved" push is held back until
		the decision has held."""
		full = frappe.get_doc(self.doctype, doc.name)
		with atomic_decision(full, DECIDE_SAVEPOINT):
			full.status = DECISION_STATUSES[decision]
			# The identity check is the authorisation for this one field write; frappe's permlevel
			# reset would otherwise drop the value for a user without permlevel-1 write.
			full.flags.ignore_permissions = True
			full.save(ignore_version=False)  # the Version row feeds the request timeline
			full.flags.ignore_permissions = False
			add_reason(full, decision == "reject", reason)
			# Normal permissions, so frappe's submit check still runs; but HRMS shares the document
			# (with submit) with its leave_approver, so the identity check is the gate that matters.
			full.submit()

	def apply_workflow_action(self, doc, action: str, rejection: bool, reason: str = "") -> None:
		"""The workflow's transition, atomically as `decide`. A submit frappe queues in the
		background decides nothing yet, and tells nobody."""
		with atomic_decision(doc, DECIDE_SAVEPOINT) as outcome:
			outcome.notify = apply_workflow_or_reload(doc, action)
			add_reason(doc, rejection, reason)

	def _team_overlaps(self, doc) -> list[dict]:
		"""Other Open/Approved leave, overlapping these dates, of the caller's own team: the employees
		the caller approves (employees_approved_by), never the team of whoever the request is routed
		to, so a department approver or HR opening someone else's request sees nobody else's leave."""
		team = employees_approved_by(frappe.session.user)
		if not team:
			return []
		rows = frappe.get_all(
			self.doctype,
			filters={
				"name": ("!=", doc.name),
				"employee": ("in", sorted(team)),
				"status": ("in", OVERLAP_STATUSES),
				"docstatus": ("<", 2),
				"from_date": ("<=", doc.to_date),
				"to_date": (">=", doc.from_date),
			},
			fields=["employee_name", "from_date", "to_date", "status"],
			order_by="from_date asc, employee_name asc",
		)
		return [
			{
				"employee_name": r.employee_name,
				"from_date": date_str(r.from_date),
				"to_date": date_str(r.to_date),
				"status": r.status,
			}
			for r in rows
		]

	# --- withdrawing

	def can_withdraw(self, doc, is_own: bool) -> bool:
		"""Exactly what `withdraw` accepts: the session employee's own Open draft. Workflow sites
		included: withdraw does not depend on the workflow."""
		return (
			is_own
			and doc.docstatus == 0
			and doc.status == "Open"
			and doc.employee == get_session_employee(required=False)
		)

	def withdraw(self, name: str, employee: str) -> dict:
		"""Cancel `employee`'s own Open draft application (HRMS gives employees no way to).

		`status` is permlevel 1, which the Employee role cannot write; after the ownership and state
		checks below the save runs with ignore_permissions, which also skips the permlevel reset
		(frappe/model/document.py validate_higher_perm_levels). The doctype's validate chain is
		skipped: it guards taking leave (balance, overlap, backdating), and withdrawing only gives
		leave back. ignore_validate also skips every other app's `validate`/`before_save` doc_events
		hooks for this save; that is intentional (only `status` changes, from a freshly loaded doc),
		while on_update hooks (share, publish, PWA notification) still run.

		With a Workflow on Leave Application, frappe's workflow check (which ignore_validate does not
		skip) would refuse the change when `status` is the workflow's state field: no workflow has a
		transition for an employee withdrawing. Withdrawing is hr_api's own action, authorised by the
		checks below, so that check is skipped for this one save. The result is final either way:
		the app's queue, count, actions and `act` all require status Open; the Leave Application
		validate guard (guard_withdrawn_leave) refuses any later change outside HR, including a desk
		workflow action, whose submit runs validate; and where `status` is the state field,
		"Cancelled" is normally no state of the workflow, so frappe offers no action on it at all.
		The draft's open Workflow Actions (frappe's desk approval list) are closed too."""
		row = frappe.db.get_value(
			self.doctype, name, ["employee", "docstatus", "status"], as_dict=True, for_update=True
		)
		if not row or row.employee != employee:
			frappe.throw(_("You can only withdraw your own requests."), frappe.PermissionError)
		if row.docstatus != 0 or row.status != "Open":
			frappe.throw(_("Only open requests can be withdrawn."))

		doc = frappe.get_doc(self.doctype, name)
		doc.status = "Cancelled"
		doc.flags.ignore_permissions = True
		doc.flags.ignore_validate = True
		doc.validate_workflow = _skip_workflow_check
		doc.save(ignore_version=False)  # the Version row feeds the request timeline
		doc.add_comment("Info", WITHDRAWN_COMMENT)
		_close_workflow_actions(doc)
		return {"name": doc.name, "status": doc.status, "removed": False}


def _employee_balance(doc) -> float | None:
	"""Balance of the requested leave type over its allocation period; None for leave without pay,
	and None when HRMS will not show it to the caller (its own access check: the employee, the
	default approver, or frappe read on the Employee or this request; a department approver hidden
	by User Permissions has none of them, and gets no actions either)."""
	if frappe.db.get_value("Leave Type", doc.leave_type, "is_lwp"):
		return None
	mco = policy.mco_leave_type()
	if mco and doc.leave_type == mco:
		# MCO has no allocation: what the consultant has left this month, as the fee run counts it
		return flt(policy.mco_balance(doc.employee)["available"])
	try:
		balance = get_leave_balance_on(
			doc.employee,
			doc.leave_type,
			doc.from_date,
			doc.to_date,
			consider_all_leaves_in_the_allocation_period=True,
			leave_application=doc.name,
		)
	except frappe.PermissionError:
		frappe.clear_last_message()
		return None
	return flt(balance)


def _skip_workflow_check() -> None:
	"""Stands in for Document.validate_workflow on the withdraw save (see `LeaveKind.withdraw`)."""


def _close_workflow_actions(doc) -> None:
	"""Mark the draft's open Workflow Actions completed, so it leaves frappe's desk approval list.
	Completed (not deleted) rows also keep frappe from creating them again on a later save."""
	action = frappe.qb.DocType("Workflow Action")
	(
		frappe.qb.update(action)
		.set(action.status, "Completed")
		.set(action.completed_by, frappe.session.user)
		.where(action.reference_doctype == doc.doctype)
		.where(action.reference_name == doc.name)
		.where(action.status == "Open")
	).run()
