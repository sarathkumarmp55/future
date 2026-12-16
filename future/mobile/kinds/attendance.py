"""Attendance Request as a request kind.

HRMS gives Attendance Request no `status` field and no approver: its state is docstatus alone, and
"approving" is an HR role submitting it (only HR roles hold submit). So (Plan 3 D1, D2, D3):
- only HR decides (`can_decide`: an HR role and frappe's read on the request);
- a rejection is hr_api's read-only `hr_api_rejected` flag on the draft (HRMS has no reject), which
  only HR may set or clear (guard_attendance_rejection); a later submit still means Approved;
- withdrawing deletes the employee's own draft, Open or Rejected, as HRMS lets the Employee role
  do; deleting also frees the dates, since HRMS's overlap check counts drafts.

HR's queue is every open request HR may submit (D13): frappe.get_list, so HR's own permissions and
User Permissions apply (an HR user restricted to a company or an employee sees only those;
approvers.audit_hr_access lists HR users an Employee User Permission restricts). It lists the
newest QUEUE_LIMIT; the count counts them all. HRMS
sends no notification for Attendance Requests; hr_api tells the employee of the decision the way
HRMS does for leave and shift (notify_decision)."""

import frappe
from frappe import _, bold
from frappe.utils import cint, date_diff, getdate

from future.mobile.connect import chain
from future.mobile.kinds.base import (
	DECIDE_OWN_REQUEST,
	Kind,
	add_reason,
	apply_workflow_or_reload,
	date_str,
	is_applicant,
	next_state,
	timeline,
)
from future.mobile.utils.approvers import hr_may_open, is_hr
from future.mobile.utils.session import get_session_employee

REJECTED_FIELD = "hr_api_rejected"
# Version `changed` docstatus values (ints in the JSON) -> D7 status.
DOCSTATUS_STATUSES = {1: "Approved", 2: "Cancelled"}
# Stored in English on the request (approving needs no comment: the submit's Version row is the
# timeline's "Request approved"); the timeline translates it on read.
REJECTED_COMMENT = "Request rejected"
# get_attendance_warnings() reasons -> approvals.get day_notes.
DAY_NOTES = {
	"Holiday": "holiday",
	"On Leave": "on_leave",
	"Attendance status unchanged": "unchanged",
	"Attendance already marked": "overwrite",
}
QUEUE_FIELDS = (
	"name",
	"employee",
	"employee_name",
	"reason",
	"custom_regularisation_reason",
	"custom_missed_punch",
	"explanation",
	"from_date",
	"to_date",
	"creation",
)
# The most rows HR's attendance queue lists (newest first). A site with years of abandoned drafts
# would otherwise list them all on day one; `count` still counts every one.
QUEUE_LIMIT = 100


class AttendanceKind(Kind):
	key = "attendance"
	doctype = "Attendance Request"
	withdraw_removes = True
	system_comments = frozenset({REJECTED_COMMENT})
	self_decision_message = DECIDE_OWN_REQUEST
	fields = (
		"name",
		"employee",
		"employee_name",
		"reason",
		"custom_regularisation_reason",
		"custom_missed_punch",
		"explanation",
		"from_date",
		"to_date",
		"half_day",
		"half_day_date",
		"include_holidays",
		"shift",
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
		"custom_regularisation_reason",
		"from_date",
		"to_date",
		"docstatus",
		REJECTED_FIELD,
		"creation",
	)
	summary_order_by = "creation desc"

	# --- reading

	def status(self, row) -> str:
		"""Submitted is Approved and cancelled is Cancelled, whoever did it (an HR desk submit after
		a rejection included). A draft HR rejected in the app is Rejected (as status_filters has
		it), else it shows its workflow state when a workflow is active, else Open."""
		if row.docstatus == 1:
			return "Approved"
		if row.docstatus == 2:
			return "Cancelled"
		if row.get(REJECTED_FIELD):
			return "Rejected"
		state_field = self.workflow_state_field()
		if state_field and row.get(state_field):
			return row.get(state_field)
		return "Open"

	def status_filters(self, status: str) -> dict:
		"""Open is what `is_open` accepts and Rejected the drafts it refuses: with a workflow, a draft
		in one of its rejection states is rejected whatever the flag holds (see status_or_filters)."""
		state_field, rejected = self.workflow_state_field(), self.rejection_states()
		if status == "Open":
			filters = {"docstatus": 0, REJECTED_FIELD: 0}
			if rejected:
				filters[state_field] = ("not in", sorted(rejected))
			return filters
		if status == "Rejected":
			return {"docstatus": 0} if rejected else {"docstatus": 0, REJECTED_FIELD: 1}
		return {"Approved": {"docstatus": 1}, "Cancelled": {"docstatus": 2}}[status]

	def status_or_filters(self, status: str) -> dict | None:
		rejected = self.rejection_states()
		if status == "Rejected" and rejected:
			return {REJECTED_FIELD: 1, self.workflow_state_field(): ("in", sorted(rejected))}
		return None

	def timeline_status(self, field: str, old, new) -> str | None:
		"""No `status` field: submitting is approving and cancelling is cancelling, so the events
		come from docstatus changes. The rejection flag is not read here: hr_api records a
		rejection with its own comment (and sets the flag without a save, so no Version row)."""
		if field == "docstatus":
			return DOCSTATUS_STATUSES.get(cint(new))
		return None

	def summary(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"title": row.get("custom_regularisation_reason") or row.reason,
			"from_date": date_str(row.from_date),
			"to_date": date_str(row.to_date),
			"days": None,
			"status": self.status(row),
			"posting_date": date_str(getdate(row.creation)),
		}

	def detail(self, doc, is_own: bool) -> dict:
		return {
			"name": doc.name,
			"kind": self.key,
			"title": doc.get("custom_regularisation_reason") or doc.reason,
			"employee": doc.employee,
			"employee_name": doc.employee_name,
			"attendance_reason": doc.reason,
			"regularisation_reason": doc.get("custom_regularisation_reason") or "",
			"missed_punch": doc.get("custom_missed_punch") or "",
			"from_date": date_str(doc.from_date),
			"to_date": date_str(doc.to_date),
			"half_day": bool(doc.half_day),
			"half_day_date": date_str(doc.half_day_date),
			"include_holidays": bool(doc.include_holidays),
			"shift": doc.shift or None,
			"days": None,
			"status": self.status(doc),
			"posting_date": date_str(getdate(doc.creation)),
			"reason": doc.explanation or "",
			"approver": None,
			"can_withdraw": self.can_withdraw(doc, is_own),
			"timeline": timeline(self, doc),
		}

	# --- deciding

	def is_open(self, doc) -> bool:
		"""A draft HR has not rejected: neither through the app (the flag) nor, with a workflow,
		into one of its rejection states."""
		if doc.docstatus != 0 or doc.get(REJECTED_FIELD):
			return False
		rejected = self.rejection_states()
		return not (rejected and doc.get(self.workflow_state_field()) in rejected)

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		"""D1: HR roles only (HRMS gives submit to nobody else and routes attendance to nobody), on a
		request frappe lets them read (D13: HR's own User Permissions apply). A request in the
		approval chain: its current level's approver, or HR Manager / System Manager on their behalf
		(connect.chain.can_act)."""
		if chain.is_chain_doc(doc, self.doctype):
			return chain.can_act(user, doc, self.doctype)
		return hr_may_open(user, self.doctype, doc)

	def has_queue(self, user: str) -> bool:
		"""D9: HR roles, who decide every attendance request outside the approval chain, and the
		chain's level approvers (connect.chain)."""
		return is_hr(user) or chain.is_chain_approver(user)

	def queue(self, user: str) -> list:
		"""The newest QUEUE_LIMIT open requests (see _queue_filters)."""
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
		"""Every open request (see _queue_filters), past QUEUE_LIMIT too."""
		filters = self._queue_filters(user)
		if filters is None:
			return 0
		if not is_hr(user):
			return len(self._chain_rows(user, filters, ["name", "employee", chain.CURRENT_APPROVER_FIELD], 0))
		# Names, not "count(name)": Frappe 16 refuses SQL functions written as strings.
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
		"""Open requests of other employees that frappe lets `user` see (get_list with `user`: D13);
		with a workflow, in a state `user` can act from. None when there is nothing to query: nobody
		but HR and the approval chain's level approvers decide, so nobody else queries. A chain
		approver outside HR gets the chain requests routed to them (_chain_or_filters)."""
		if not is_hr(user):
			if not chain.is_chain_approver(user):
				return None
			return {"docstatus": 0, REJECTED_FIELD: 0, chain.CURRENT_APPROVER_FIELD: user}
		filters = {"docstatus": 0, REJECTED_FIELD: 0}
		employee = get_session_employee(required=False)
		if employee:
			filters["employee"] = ("!=", employee)
		workflow_filters = self.workflow_queue_filters(user, exclude=self.rejection_states())
		if workflow_filters is None:
			return None
		filters.update(workflow_filters)
		return filters

	def _chain_rows(self, user: str, filters: dict, fields: list, limit: int) -> list:
		"""A chain approver outside HR: the chain requests routed to them (`limit` applied after the
		per-row re-check; 0 for all), as the leave queue reads its rows (get_all: the routing is the gate, re-checked per row by can_act; frappe's role
		permissions may give them no read at all, only the chain's share)."""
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
		"""HR's queue: requests outside the approval chain, and chain requests at the level `user`
		holds (a chain request shows only to its current level's approver)."""
		return [[chain.LEVEL_FIELD, "=", 0], [chain.CURRENT_APPROVER_FIELD, "=", user]]

	def queue_row(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"title": row.get("custom_regularisation_reason") or row.reason,
			"employee_name": row.employee_name,
			"attendance_reason": row.reason,
			"regularisation_reason": row.get("custom_regularisation_reason") or "",
			"missed_punch": row.get("custom_missed_punch") or "",
			"from_date": date_str(row.from_date),
			"to_date": date_str(row.to_date),
			"days": None,
			"posting_date": date_str(getdate(row.creation)),
			"reason": row.explanation or "",
		}

	def context(self, doc) -> dict:
		"""What approving would do on each day it would not simply mark: {"day_notes": [{"date",
		"note": "holiday" | "on_leave" | "unchanged" | "overwrite"}]} (HRMS's own warnings)."""
		warnings = frappe.get_doc(self.doctype, doc.name).get_attendance_warnings()
		return {
			"day_notes": [
				{"date": date_str(getdate(w["date"])), "note": DAY_NOTES[w["reason"]]}
				for w in warnings
				if w.get("reason") in DAY_NOTES
			]
		}

	def self_decision_blocked(self, doc, decision: str) -> bool:
		"""D6: nobody decides their own attendance request, approve or reject."""
		return is_applicant(doc)

	def is_rejection(self, workflow: str, transition) -> bool:
		"""No `status` field, so the rule reads the transition's next state (is_rejection_state)."""
		return is_rejection_state(next_state(workflow, transition))

	def rejection_states(self) -> frozenset[str]:
		"""The active workflow's rejection states (is_rejection_state); empty without a workflow."""
		workflow = self.workflow()
		if not workflow:
			return frozenset()
		return frozenset(
			s.state for s in frappe.get_cached_doc("Workflow", workflow).states if is_rejection_state(s)
		)

	def decide(self, doc, decision: str, reason: str) -> None:
		"""Approve: HR submits with its own permissions, and HRMS marks the attendance. Reject (D2):
		hr_api's flag, set without a save, so no HRMS validation can refuse it, plus the comment the
		timeline shows. The employee is told either way."""
		full = frappe.get_doc(self.doctype, doc.name)
		if decision == "approve":
			refuse_when_nothing_to_mark(full, _nothing_to_approve())
			full.docstatus = 1  # submit(), keeping its Version row (the timeline) under tests too
			full.save(ignore_version=False)
			status = "Approved"
		else:
			full.db_set(REJECTED_FIELD, 1)
			full.add_comment("Info", REJECTED_COMMENT)
			status = "Rejected"
		add_reason(full, decision == "reject", reason)
		notify_decision(full, status)

	def apply_workflow_action(self, doc, action: str, rejection: bool, reason: str = "") -> None:
		"""As `decide`: approving answers with our sentence when there is nothing to approve; a
		rejection never fails on that check (D2: rejecting is not marking anything); the employee is
		told once the request is approved (submitted) or rejected. A submit frappe queues in the
		background (the doctype's queue_in_background) decides nothing yet: `doc` is reloaded and
		nobody is told."""
		if rejection:
			doc.validate_no_attendance_to_create = _nothing_to_check
		else:
			refuse_when_nothing_to_mark(doc, _nothing_to_approve())
		applied = apply_workflow_or_reload(doc, action)
		add_reason(doc, rejection, reason)
		if not applied:
			return
		if rejection:
			notify_decision(doc, "Rejected")
		elif doc.docstatus == 1:
			notify_decision(doc, "Approved")

	# --- withdrawing

	def can_withdraw(self, doc, is_own: bool) -> bool:
		"""Exactly what `withdraw` accepts: the session employee's own draft, Open or Rejected."""
		return is_own and doc.docstatus == 0 and doc.employee == get_session_employee(required=False)

	def withdraw(self, name: str, employee: str) -> dict:
		"""Delete `employee`'s own draft (D3), with the caller's own permissions: HRMS grants the
		Employee role delete, and a site that took it away answers PermissionError. What pointed
		at the request goes with it (kinds.base.remove_request_references)."""
		row = frappe.db.get_value(
			self.doctype, name, ["employee", "docstatus"], as_dict=True, for_update=True
		)
		if not row or row.employee != employee:
			frappe.throw(_("You can only withdraw your own requests."), frappe.PermissionError)
		if row.docstatus != 0:
			frappe.throw(_("Only open requests can be withdrawn."))
		frappe.delete_doc(self.doctype, name)
		return {"name": name, "status": "Cancelled", "removed": True}


def is_rejection_state(state) -> bool:
	"""A Workflow Document State that rejects an attendance request: it leaves the request a draft
	(doc_status 0; submitting is approving, and an open draft cannot be cancelled) and is named
	"Rejected" or sets hr_api_rejected."""
	if not state or cint(state.doc_status) != 0:
		return False
	return state.state == "Rejected" or (
		state.update_field == REJECTED_FIELD and bool(cint(state.update_value))
	)


def _nothing_to_check() -> None:
	"""Stands in for HRMS's validate_no_attendance_to_create on a workflow rejection."""


def _nothing_to_approve() -> str:
	return _("Nothing to approve: every day is a holiday, on leave or already marked that way.")


def refuse_when_nothing_to_mark(doc, message: str) -> None:
	"""Answer HRMS's "every day skipped" check with `message` on this Document's next save or
	submit. HRMS's own last validate step (validate_no_attendance_to_create) answers with an HTML
	table (msgprint as_table); the sentence takes its place at that step, after HRMS's date, shift,
	half-day and overlap checks, so those keep their own messages and the warnings compare existing
	attendance by the shift HRMS has just resolved."""

	def refuse():
		if nothing_to_mark(doc):
			frappe.throw(message)

	doc.validate_no_attendance_to_create = refuse


def notify_decision(doc, status: str) -> None:
	"""Tell the employee HR's decision ("Approved" / "Rejected") as HRMS tells them a leave or shift
	decision (PWANotificationsMixin.notify_approval_status: the same PWA Notification and message),
	which HRMS does not do for Attendance Requests. Nobody is told about their own decision."""
	from_user = frappe.session.user
	to_user = frappe.db.get_value("Employee", doc.employee, "user_id")
	if not to_user or to_user == from_user:
		return
	full_name = frappe.db.get_value("User", from_user, "full_name")
	frappe.get_doc(
		{
			"doctype": "PWA Notification",
			"from_user": from_user,
			"to_user": to_user,
			"message": f"{bold('Your')} {bold(doc.doctype)} {doc.name} has been {bold(status)} by {bold(full_name)}",
			"reference_document_type": doc.doctype,
			"reference_document_name": doc.name,
		}
	).insert(ignore_permissions=True)


def nothing_to_mark(doc) -> bool:
	"""HRMS's own rule (AttendanceRequest.validate_no_attendance_to_create): every day of the
	request would be skipped (a holiday, on leave, or attendance already that status) and none
	would overwrite an existing record, so submitting it would mark nothing."""
	warnings = doc.get_attendance_warnings()
	return len(warnings) == date_diff(doc.to_date, doc.from_date) + 1 and not any(
		w["action"] == "Overwrite" for w in warnings
	)
