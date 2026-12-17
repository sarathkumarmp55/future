"""A manpower requisition (MRF, HRMS Job Requisition) as a request kind, for HR Managers only.

HR Managers approve, reject (reason) or ask the requester a clarification (question) from the app's
Approvals (future.hr.mrf.flow does each). Like Resignation, the kind has an approvals queue and nothing
else: it is not the employee's request in the app (`in_my_requests` False; the requester has
connect.mrf), and nothing is withdrawn here. The kind only shows while MRF is switched on in Future HR
Settings, and only in Future ESS (`X-Future-App: ess`). The queue is the Pending requisitions; one
waiting for the requester's answer is not in it.

`detail` carries everything ESSP §5.4's approved-MRF dashboard lists (department, designation, MRF type,
work location, JD, vacancies, TAT, requester, status) plus the clarifications and the TAT tracking."""

from typing import ClassVar

import frappe
from frappe import _
from frappe.utils import cint

from future.hr.mrf import flow, permissions
from future.hr.performance.policy import SETTINGS
from future.mobile.connect.context import client_app
from future.mobile.kinds.base import (
	DECIDE_OWN_REQUEST,
	Kind,
	author,
	date_str,
	timeline,
)

QUEUE_FIELDS = (
	"name",
	"requested_by",
	"requested_by_name",
	"designation",
	"no_of_positions",
	"posting_date",
	"custom_expected_joining",
	"custom_mrf_type",
	"status",
	"creation",
)
# MRF status -> the app's common status (D7)
STATUSES = {
	flow.PENDING: "Open",
	flow.CLARIFY: "Open",
	flow.APPROVED: "Approved",
	"Filled": "Approved",
	"On Hold": "Approved",
	flow.REJECTED: "Rejected",
	"Cancelled": "Cancelled",
}


class MrfKind(Kind):
	key = "mrf"
	doctype = "Job Requisition"
	decide_ptype = "write"
	in_my_requests = False
	employee_detail = False
	self_decision_message = DECIDE_OWN_REQUEST
	extra_decisions: ClassVar[dict[str, tuple[str, str]]] = {
		"clarify": ("Ask clarification", "Please write the question.")
	}
	fields = (
		*QUEUE_FIELDS,
		"docstatus",
		"department",
		"custom_work_location",
		"custom_replacement_for",
		"custom_jd",
		"description",
		"reason_for_requesting",
		"custom_remarks",
		"custom_tat_category",
		"custom_tat_days",
		"custom_tat_due",
		"custom_decided_by",
		"custom_reject_reason",
		"owner",
	)
	summary_fields = QUEUE_FIELDS

	# --- reading

	def workflow(self) -> str | None:
		return None

	def _enabled(self) -> bool:
		"""One cached settings read (not policy.settings(), which loads every table of the Single:
		bootstrap asks has_queue on every app start)."""
		return bool(cint(frappe.db.get_single_value(SETTINGS, "mrf_enabled")))

	def status(self, row) -> str:
		return STATUSES.get(row.status, "Open")

	def status_filters(self, status: str) -> dict:
		return {"status": ("in", [s for s, common in STATUSES.items() if common == status])}

	def _title(self, row) -> str:
		return f"{row.designation} ({cint(row.no_of_positions)})"

	def _row(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"employee": row.requested_by,
			"employee_name": row.requested_by_name,
			"title": self._title(row),
			"mrf_type": row.custom_mrf_type,
			"from_date": date_str(row.posting_date),
			"to_date": date_str(row.custom_expected_joining),
			"status": self.status(row),
		}

	def summary(self, row) -> dict:
		return {**self._row(row), "days": None, "posting_date": date_str(row.posting_date)}

	def detail(self, doc, is_own: bool) -> dict:
		clarifications = frappe.get_all(
			"MRF Clarification",
			filters={"parent": doc.name, "parenttype": self.doctype, "parentfield": "custom_clarification"},
			fields=["question", "asked_by", "asked_on", "answer", "answered_on"],
			order_by="idx asc",
		)
		replacement = doc.custom_replacement_for
		return {
			**self.summary(doc),
			"employee_name": doc.requested_by_name,
			"reason": doc.reason_for_requesting or "",
			"approver": None,
			"can_withdraw": False,
			"timeline": [] if is_own else timeline(self, doc),
			"mrf_status": doc.status,
			"department": doc.department,
			"designation": doc.designation,
			"mrf_type": doc.custom_mrf_type,
			"replacement_for": replacement or None,
			"replacement_for_name": (
				frappe.db.get_value("Employee", replacement, "employee_name") if replacement else None
			),
			"work_location": doc.custom_work_location,
			"job_description": doc.custom_jd or doc.description or None,
			"no_of_positions": cint(doc.no_of_positions),
			"tat_category": doc.custom_tat_category,
			"tat_days": cint(doc.custom_tat_days),
			"tat_due": date_str(doc.custom_tat_due),
			"days_left": flow.days_left(doc),
			"positions_filled": flow.positions_filled(doc.name),
			"requested_by": doc.requested_by,
			"requested_by_name": doc.requested_by_name,
			"expected_joining": date_str(doc.custom_expected_joining),
			"remarks": doc.custom_remarks or None,
			"decided_by": author(doc.custom_decided_by) if doc.custom_decided_by else None,
			"reject_reason": doc.custom_reject_reason or None,
			"clarifications": [
				{
					"question": c.question,
					"asked_by_name": author(c.asked_by) if c.asked_by else None,
					"asked_on": str(c.asked_on) if c.asked_on else None,
					"answer": c.answer or None,
					"answered_on": str(c.answered_on) if c.answered_on else None,
				}
				for c in clarifications
			],
		}

	# --- deciding (HR Managers, never on their own requisition: future.hr.mrf.permissions)

	def is_open(self, doc) -> bool:
		return doc.status == flow.PENDING

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		"""Opens the request in Approvals: an HR Manager while MRF is on (their own included, to see
		it; self_decision_blocked keeps them from deciding it)."""
		return permissions.is_decider(user) and self._enabled()

	def has_queue(self, user: str) -> bool:
		"""Only Future ESS shows an MRF Approvals tab (design §14): Future Connect, which sends
		`X-Future-App: connect` or (1.0.3) nothing, gets no queue, count or tab. get and act go by
		can_decide, so a requisition still opens and is decided from ESS."""
		return client_app() == "ess" and permissions.is_decider(user) and self._enabled()

	def queue(self, user: str) -> list:
		if not self.has_queue(user):
			return []
		return frappe.get_all(
			self.doctype,
			filters={"status": flow.PENDING},
			fields=list(QUEUE_FIELDS),
			order_by="creation desc, name desc",
		)

	def count(self, user: str) -> int:
		return frappe.db.count(self.doctype, {"status": flow.PENDING}) if self.has_queue(user) else 0

	def queue_row(self, row) -> dict:
		return self._row(row)

	def self_decision_blocked(self, doc, decision: str) -> bool:
		return permissions.requester_user(doc) == frappe.session.user

	def decide(self, doc, decision: str, reason: str) -> None:
		if decision == "approve":
			flow.approve(doc.name)
		elif decision == "reject":
			flow.reject(doc.name, reason)
		else:
			flow.ask_clarification(doc.name, reason)

	# --- withdrawing: never here (the requester has connect.mrf)

	def can_withdraw(self, doc, is_own: bool) -> bool:
		return False

	def withdraw(self, name: str, employee: str) -> dict:
		frappe.throw(_("A manpower requisition cannot be withdrawn here. Please contact HR."))
