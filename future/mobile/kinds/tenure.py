"""A tenure review (probation, trainee period or contract end) as a request kind, for the recommenders only.

The reporting manager and then the HOD recommend (future.hr.tenure.flow.recommend); HR Managers decide
afterwards, in the desk. Like Resignation, the kind has an approvals queue and nothing else: it is not
the employee's request in the app (`in_my_requests` False, and the employee has no access to it), and
nothing is withdrawn here. The kind only shows while Tenure Reviews is switched on in Future HR Settings.

Decisions are the two recommendations ("approve" / "reject"). Their buttons and the way a stored
recommendation reads depend on the review type (BUTTONS here, desk.LABELS). They need no submit
permission (a review is never submitted): frappe's read on it, which permissions.py gives the recommenders."""

import frappe
from frappe import _
from frappe.utils import getdate

from future.hr.tenure import desk, flow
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
	"review_type",
	"milestone_date",
	"status",
	"creation",
)
SETTINGS = "Future HR Settings"
HR_ROLES = ("HR Manager", "HR User")
# review type -> the approve / reject button labels
BUTTONS = {
	"Probation": {"approve": "Recommend confirmation", "reject": "Recommend extension"},
	"Trainee": {"approve": "Recommend completion", "reject": "Recommend extension"},
	"Contract": {"approve": "Recommend renewal", "reject": "Do not renew"},
}
# The recommenders' words as the base kind words them, for a type that is not in BUTTONS
DEFAULT_BUTTONS = {"approve": "Recommend", "reject": "Not Recommended"}


class TenureKind(Kind):
	key = "tenure"
	doctype = "Tenure Review"
	decide_ptype = "read"
	decision_labels = DEFAULT_BUTTONS
	in_my_requests = False
	employee_detail = False
	self_decision_message = DECIDE_OWN_REQUEST
	fields = (
		*QUEUE_FIELDS,
		"employment_type",
		"designation",
		"department",
		"rm_user",
		"hod_user",
		"rm_recommendation",
		"rm_remark",
		"hod_recommendation",
		"owner",
	)
	summary_fields = QUEUE_FIELDS

	# --- reading (the permlevel-1 fields are read with frappe.db: the caller is a recommender)

	def workflow(self) -> str | None:
		return None

	def status(self, row) -> str:
		return {"Open": "Open", "Cancelled": "Rejected"}.get(row.status, "Approved")

	def status_filters(self, status: str) -> dict:
		return {
			"Open": {"status": "Open"},
			"Rejected": {"status": "Cancelled"},
			"Approved": {"status": ("in", ("Pending HR Decision", "Closed"))},
			"Cancelled": {"status": "Cancelled"},
		}[status]

	def timeline_status(self, field: str, old, new) -> str | None:
		return new if field == "status" and new else None

	def _title(self, row) -> str:
		return _("{0} review").format(_(row.review_type))

	def _joining(self, employees) -> dict:
		return dict(
			frappe.get_all(
				"Employee",
				{"name": ("in", list(employees))},
				["name", "date_of_joining"],
				as_list=True,
			)
		)

	def prefetch_summaries(self, rows: list) -> None:
		joined = self._joining({r.employee for r in rows})
		for r in rows:
			r.date_of_joining = joined.get(r.employee)

	def summary(self, row) -> dict:
		if "date_of_joining" not in row:
			self.prefetch_summaries([row])
		return {
			"name": row.name,
			"kind": self.key,
			"title": self._title(row),
			"from_date": date_str(row.date_of_joining),
			"to_date": date_str(row.milestone_date),
			"days": None,
			"status": self.status(row),
			"posting_date": date_str(getdate(row.creation)),
		}

	def detail(self, doc, is_own: bool) -> dict:
		"""What a recommender sees. The reporting manager's recommendation and remark are shown to the HOD
		only, and the timeline to HR only (it names who recommended)."""
		is_hod = frappe.session.user == doc.hod_user and doc.rm_user != doc.hod_user
		show_rm = is_hod and not is_own and doc.rm_recommendation in ("Recommended", "Not Recommended")
		hr = bool(set(frappe.get_roles()) & set(HR_ROLES)) and not is_own
		self.prefetch_summaries([doc])
		labels = desk.LABELS.get(doc.review_type, {})
		return {
			**self.summary(doc),
			"employee": doc.employee,
			"employee_name": doc.employee_name,
			"reason": "",
			"approver": None,
			"can_withdraw": False,
			"timeline": timeline(self, doc) if hr else [],
			"review_type": doc.review_type,
			"milestone_date": date_str(doc.milestone_date),
			"date_of_joining": date_str(doc.date_of_joining),
			"employment_type": doc.employment_type or None,
			"designation": doc.designation or None,
			"department": doc.department or None,
			"rm_recommendation_label": (
				labels.get(doc.rm_recommendation, doc.rm_recommendation) if show_rm else None
			),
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
		return doc.status == "Open" and self._current_step(doc) is not None

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		step = self._current_step(doc)
		return bool(step and step[1] and step[1] == user)

	def action_details(self, doc) -> list[dict]:
		"""The base decisions, worded for the review type."""
		buttons = BUTTONS.get(doc.review_type, DEFAULT_BUTTONS)
		return [{**d, "label": _(buttons[d["action"]])} for d in super().action_details(doc)]

	def has_queue(self, user: str) -> bool:
		"""Tenure Reviews is on, and the user is, or was, the reporting manager or HOD on any review (so
		the tab does not appear for everyone). Off: no tab at all (one cached settings read)."""
		if not frappe.db.get_single_value(SETTINGS, "tenure_enabled"):
			return False
		return bool(
			frappe.db.sql(
				"select 1 from `tabTenure Review` where rm_user = %(u)s or hod_user = %(u)s limit 1",
				{"u": user},
			)
		)

	def queue(self, user: str) -> list:
		rows = {}
		for filters in self._queue_filters(user):
			for r in frappe.get_all(self.doctype, filters=filters, fields=list(QUEUE_FIELDS)):
				rows[r.name] = r
		rows = sorted(rows.values(), key=lambda r: (r.creation, r.name), reverse=True)
		self.prefetch_summaries(rows)
		return rows

	def count(self, user: str) -> int:
		return len(
			{
				name
				for filters in self._queue_filters(user)
				for name in frappe.get_all(self.doctype, filters=filters, pluck="name")
			}
		)

	def _queue_filters(self, user: str) -> list[dict]:
		return [
			{"status": "Open", "rm_user": user, "rm_recommendation": "Pending"},
			{
				"status": "Open",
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
			"title": self._title(row),
			"from_date": date_str(row.date_of_joining),
			"to_date": date_str(row.milestone_date),
			"status": self.status(row),
		}

	def self_decision_blocked(self, doc, decision: str) -> bool:
		return is_applicant(doc)

	def decide(self, doc, decision: str, reason: str) -> None:
		"""Recommend or Not Recommended, as the session user (the flow checks it is their turn)."""
		flow.recommend(doc.name, frappe.session.user, decision, reason)

	# --- withdrawing: never (the employee has no part in a tenure review)

	def can_withdraw(self, doc, is_own: bool) -> bool:
		return False

	def withdraw(self, name: str, employee: str) -> dict:
		frappe.throw(_("A tenure review cannot be withdrawn here. Please contact HR."))
