"""Resignation as a request kind, for the recommenders only.

The reporting manager and then the HOD give a recommendation on a resignation HR sent for it
(future.hr.resignation.flow.recommend); HR Managers decide afterwards, in the desk. So the kind has an
approvals queue and nothing else: it is not the employee's request in the app (`in_my_requests`
False: requests.mine lists none; the employee has connect.resignation), and nothing is withdrawn here.

Decisions are Recommend ("approve") and Not Recommended ("reject"). They need no submit permission
(a resignation is never submitted): frappe's read on it, which permissions.py gives the recommenders."""

import frappe
from frappe import _
from frappe.utils import date_diff, getdate

from future.hr.resignation import flow
from future.mobile.kinds.base import (
	DECIDE_OWN_REQUEST,
	Kind,
	date_str,
	is_applicant,
	timeline,
)

QUEUE_FIELDS = (
	"name",
	"employee",
	"employee_name",
	"reason",
	"resignation_date",
	"proposed_lwd",
	"status",
	"creation",
)
TITLE_LENGTH = 60
UNDECIDED = ("Submitted", "Under Review", "Pending Approval")
DECISION_LABELS = {"approve": "Recommend", "reject": "Not Recommended"}


class ResignationKind(Kind):
	key = "resignation"
	doctype = "Resignation"
	decide_ptype = "read"
	decision_labels = DECISION_LABELS
	in_my_requests = False
	employee_detail = False
	self_decision_message = DECIDE_OWN_REQUEST
	fields = (
		*QUEUE_FIELDS,
		"resignation_letter",
		"sent_for_recommendation",
		"rm_user",
		"hod_user",
		"rm_recommendation",
		"hod_recommendation",
		"rm_remark",
		"owner",
	)
	summary_fields = QUEUE_FIELDS

	# --- reading (the permlevel-1 fields are read with frappe.db: the caller is a recommender)

	def workflow(self) -> str | None:
		return None

	def status(self, row) -> str:
		if row.status in UNDECIDED:
			return "Open"
		return "Rejected" if row.status == "Rejected" else "Approved"

	def status_filters(self, status: str) -> dict:
		return {
			"Open": {"status": ("in", UNDECIDED)},
			"Rejected": {"status": "Rejected"},
			"Approved": {"status": ("not in", (*UNDECIDED, "Rejected"))},
			"Cancelled": {"status": "Cancelled"},
		}[status]

	def timeline_status(self, field: str, old, new) -> str | None:
		return new if field == "status" and new else None

	def _days(self, row) -> int:
		return date_diff(row.proposed_lwd, row.resignation_date)

	def summary(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"title": (row.reason or "")[:TITLE_LENGTH],
			"from_date": date_str(row.resignation_date),
			"to_date": date_str(row.proposed_lwd),
			"days": self._days(row),
			"status": self.status(row),
			"posting_date": date_str(getdate(row.creation)),
		}

	def detail(self, doc, is_own: bool) -> dict:
		"""What a recommender (or the employee, through requests.get) sees. The reporting manager's
		recommendation and remark are shown to the HOD only; the employee gets neither, nor a timeline
		that would name them."""
		show_rm = not is_own and doc.rm_recommendation in ("Recommended", "Not Recommended")
		return {
			"name": doc.name,
			"kind": self.key,
			"title": (doc.reason or "")[:TITLE_LENGTH],
			"employee": doc.employee,
			"employee_name": doc.employee_name,
			"from_date": date_str(doc.resignation_date),
			"to_date": date_str(doc.proposed_lwd),
			"days": self._days(doc),
			"status": self.status(doc),
			"posting_date": date_str(getdate(doc.creation)),
			"reason": doc.reason or "",
			"approver": None,
			"can_withdraw": False,
			"timeline": [] if is_own else timeline(self, doc),
			"resignation_date": date_str(doc.resignation_date),
			"proposed_lwd": date_str(doc.proposed_lwd),
			"letter": doc.resignation_letter or None,
			"rm_recommendation": doc.rm_recommendation if show_rm else None,
			"rm_remark": (doc.rm_remark or None) if show_rm else None,
		}

	# --- deciding

	def _current_step(self, row) -> tuple[str, str | None] | None:
		"""("rm", the RM's user) while the RM step is Pending, then ("hod", the HOD's user) while
		the HOD step is; None when no step waits."""
		if row.rm_recommendation == "Pending":
			return "rm", row.rm_user
		if row.hod_recommendation == "Pending":
			return "hod", row.hod_user
		return None

	def is_open(self, doc) -> bool:
		return (
			doc.status == "Under Review"
			and bool(doc.sent_for_recommendation)
			and self._current_step(doc) is not None
		)

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		step = self._current_step(doc)
		return bool(step and step[1] and step[1] == user)

	def has_queue(self, user: str) -> bool:
		"""The user is, or was, the reporting manager or HOD on any resignation (so the tab does not
		appear for everyone)."""
		return bool(
			frappe.db.sql(
				"select 1 from `tabResignation` where rm_user = %(u)s or hod_user = %(u)s limit 1",
				{"u": user},
			)
		)

	def queue(self, user: str) -> list:
		rows = {}
		for filters in self._queue_filters(user):
			for r in frappe.get_all(self.doctype, filters=filters, fields=list(QUEUE_FIELDS)):
				rows[r.name] = r
		return sorted(rows.values(), key=lambda r: (r.creation, r.name), reverse=True)

	def count(self, user: str) -> int:
		return len(
			{
				name
				for filters in self._queue_filters(user)
				for name in frappe.get_all(self.doctype, filters=filters, pluck="name")
			}
		)

	def _queue_filters(self, user: str) -> list[dict]:
		base = {"status": "Under Review", "sent_for_recommendation": 1}
		return [
			{**base, "rm_user": user, "rm_recommendation": "Pending"},
			{
				**base,
				"hod_user": user,
				"hod_recommendation": "Pending",
				"rm_recommendation": ("!=", "Pending"),
			},
		]

	def queue_row(self, row) -> dict:
		return {
			"name": row.name,
			"kind": self.key,
			"employee": row.employee,
			"employee_name": row.employee_name,
			"title": (row.reason or "")[:TITLE_LENGTH],
			"from_date": date_str(row.resignation_date),
			"to_date": date_str(row.proposed_lwd),
			"status": self.status(row),
		}

	def self_decision_blocked(self, doc, decision: str) -> bool:
		return is_applicant(doc)

	def decide(self, doc, decision: str, reason: str) -> None:
		"""Recommend or Not Recommended, as the session user (the flow checks it is their turn)."""
		flow.recommend(doc.name, frappe.session.user, decision, reason)

	# --- withdrawing: never (the employee withdraws through HR)

	def can_withdraw(self, doc, is_own: bool) -> bool:
		return False

	def withdraw(self, name: str, employee: str) -> dict:
		frappe.throw(_("A resignation cannot be withdrawn here. Please contact HR."))
