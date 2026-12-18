"""Travel Request as a request kind (travel policy FHP001, TR-31).

A Travel Request asks to make an inland trip, with an estimate and an optional advance. While the travel
policy is on it is approved level by level by the travel matrix's levels through the approval chain
(future.hr.travel.request, connect.chain): the current level's approver (custom_current_approver), or HR
Manager / System Manager on their behalf, decides it; the final approval submits it and creates its Employee
Advance; a rejection keeps the draft, marked rejected. A request outside the chain (nobody set to approve
it) is HR's to decide.

- `status`: Open (an undecided draft), Approved (submitted), Rejected, Cancelled.
- The kind is new: an Approvals tab only while the policy is on, and only for app builds that ask for it
  (`X-Future-Kinds: travel`, connect.context.client_kinds), so released builds (Future Connect 1.0.5 and
  older) never see it in approvals.counts / dashboard. Asked for by name, it answers any build.
- Deciding needs frappe's read on it (the chain shares it with each approver); the chain is the
  authorisation for the submit (an approver holds no role on Travel Request).
- Nothing is withdrawn here: the employee asks the approver to reject it."""

import frappe
from frappe import _
from frappe.utils import cint, date_diff, flt, get_datetime, getdate

from future.hr.travel import request as travel_request
from future.hr.travel.policy import SETTINGS, enabled
from future.mobile.connect import chain
from future.mobile.connect.context import client_kinds
from future.mobile.kinds.base import DECIDE_OWN_REQUEST, Kind, date_str, is_applicant, timeline, user_ref
from future.mobile.utils.approvers import hr_may_open
from future.mobile.utils.session import get_session_employee

KEY = "travel"
# A queue row's shared name cache (share_names), never sent.
NAMES_KEY = "_names"
REJECTED_FIELD = chain.CLR_REJECTED_FIELD
DOCSTATUS_STATUSES = {1: "Approved", 2: "Cancelled"}
TRIP_FIELDS = (
	"custom_from_city",
	"custom_to_city",
	"custom_city_category",
	"custom_distance_km",
	"custom_trip_start",
	"custom_trip_end",
	"custom_mode",
	"custom_travel_class",
	"custom_purpose",
	"custom_company_booked_hotel",
	"custom_estimated_cost",
	"custom_advance_needed",
	"custom_advance_amount",
	"custom_employee_advance",
)
QUEUE_FIELDS = (
	"name",
	"employee",
	"employee_name",
	"company",
	"purpose_of_travel",
	"custom_from_city",
	"custom_to_city",
	"custom_trip_start",
	"custom_trip_end",
	"custom_purpose",
	"custom_estimated_cost",
	"custom_advance_amount",
	"creation",
	chain.LEVEL_FIELD,
	chain.CURRENT_APPROVER_FIELD,
	chain.LEVELS_FIELD,
	chain.TRAIL_FIELD,
)
QUEUE_LIMIT = 100


class TravelKind(Kind):
	key = KEY
	doctype = travel_request.DOCTYPE
	opt_in = True
	decide_ptype = "read"
	system_comments = frozenset({chain.REJECTED_COMMENT})
	self_decision_message = DECIDE_OWN_REQUEST
	fields = (
		"name",
		"employee",
		"employee_name",
		"company",
		"purpose_of_travel",
		"description",
		*TRIP_FIELDS,
		REJECTED_FIELD,
		"docstatus",
		"creation",
		"owner",
		chain.LEVEL_FIELD,
		chain.CURRENT_APPROVER_FIELD,
		chain.LEVELS_FIELD,
		chain.TRAIL_FIELD,
	)
	summary_fields = (
		"name",
		"company",
		"purpose_of_travel",
		"custom_from_city",
		"custom_to_city",
		"custom_trip_start",
		"custom_trip_end",
		"custom_purpose",
		"custom_estimated_cost",
		"custom_advance_amount",
		REJECTED_FIELD,
		"docstatus",
		"creation",
	)

	# --- reading

	def status(self, row) -> str:
		if cint(row.docstatus) in DOCSTATUS_STATUSES:
			return DOCSTATUS_STATUSES[cint(row.docstatus)]
		return "Rejected" if cint(row.get(REJECTED_FIELD)) else "Open"

	def status_filters(self, status: str) -> dict:
		return {
			"Open": {"docstatus": 0, REJECTED_FIELD: 0},
			"Rejected": {"docstatus": 0, REJECTED_FIELD: 1},
			"Approved": {"docstatus": 1},
			"Cancelled": {"docstatus": 2},
		}[status]

	def timeline_status(self, field: str, old, new) -> str | None:
		"""Submitting is approving, cancelling is cancelling; a rejection is the chain's comment."""
		if field == "docstatus":
			return DOCSTATUS_STATUSES.get(cint(new))
		return None

	def summary(self, row) -> dict:
		currency, precision = _money(row.company)
		return {
			"name": row.name,
			"kind": self.key,
			"title": _title(row),
			"from_date": _date(row.custom_trip_start),
			"to_date": _date(row.custom_trip_end),
			"days": _days(row),
			"status": self.status(row),
			"posting_date": date_str(getdate(row.creation)),
			"amount": flt(row.custom_estimated_cost, precision),
			"advance_amount": flt(row.custom_advance_amount, precision),
			"currency": currency,
			"precision": precision,
		}

	def detail(self, doc, is_own: bool) -> dict:
		from future.mobile.connect import progress  # progress imports the kinds

		currency, precision = _money(doc.company)
		levels = chain.doc_levels(doc, self.doctype)
		level = chain.level_of(doc, self.doctype)
		steps = progress.steps(doc, self.doctype)  # once: the levels' states and the progress
		return {
			"name": doc.name,
			"kind": self.key,
			"title": _title(doc),
			"employee": doc.employee,
			"employee_name": doc.employee_name,
			"from_date": _date(doc.custom_trip_start),
			"to_date": _date(doc.custom_trip_end),
			"days": _days(doc),
			"status": self.status(doc),
			"posting_date": date_str(getdate(doc.creation)),
			"reason": doc.custom_purpose or "",
			"approver": user_ref(doc.get(chain.CURRENT_APPROVER_FIELD)),
			"can_withdraw": False,
			"timeline": timeline(self, doc),
			"from_city": doc.custom_from_city or "",
			"to_city": doc.custom_to_city or "",
			"city_category": doc.custom_city_category or "",
			"distance_km": flt(doc.custom_distance_km),
			"trip_start": _datetime(doc.custom_trip_start),
			"trip_end": _datetime(doc.custom_trip_end),
			"mode": doc.custom_mode or "",
			"travel_class": doc.custom_travel_class or "",
			"purpose": doc.custom_purpose or "",
			"purpose_of_travel": doc.purpose_of_travel or "",
			"company_booked_hotel": bool(cint(doc.custom_company_booked_hotel)),
			"estimated_cost": flt(doc.custom_estimated_cost, precision),
			"advance_needed": bool(cint(doc.custom_advance_needed)),
			"advance_amount": flt(doc.custom_advance_amount, precision),
			"employee_advance": doc.custom_employee_advance or None,
			"amount": flt(doc.custom_estimated_cost, precision),
			"currency": currency,
			"precision": precision,
			"level": level,
			# the level holding an open request; none once it is decided
			"level_label": _(levels[level - 1][1]) if self.is_open(doc) and 0 < level <= len(levels) else "",
			"levels": _levels(levels, steps),
			"progress": steps,
		}

	# --- deciding

	def is_open(self, doc) -> bool:
		return cint(doc.docstatus) == 0 and not cint(doc.get(REJECTED_FIELD))

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		"""In the chain: its current level's approver, or HR Manager / System Manager on their behalf
		(chain.can_act). Outside it (TR-33): only while the policy is on, an HR Manager / System Manager who
		is not the applicant, with frappe's read on it (request.may_decide_unrouted); a stock request with the
		policy off is nobody's to decide here."""
		if chain.is_chain_doc(doc, self.doctype):
			return chain.can_act(user, doc, self.doctype)
		return travel_request.may_decide_unrouted(user, doc) and hr_may_open(user, self.doctype, doc)

	def has_queue(self, user: str) -> bool:
		"""The app build asks for the kind, and the user approves travel requests: one of the settings'
		travel approvers while the policy is on, or the current approver of an open routed request (also
		after the policy is switched off: a request already on its levels is still decided on them)."""
		if KEY not in client_kinds():  # a released build: not even a query
			return False
		if enabled():
			named = {
				frappe.db.get_single_value(SETTINGS, field)
				for field in ("travel_hr_head", "travel_finance_head", "travel_management_user")
			}
			if user in named:
				return True
		return bool(self._rows(user, ["name"], 1))

	def queue(self, user: str) -> list:
		"""Open requests on their levels waiting for `user`, switch on or off (as the Desk and the expense
		kind: a stored level list is honoured after the switch goes off)."""
		rows = self._rows(user, list(QUEUE_FIELDS), QUEUE_LIMIT)
		share_names(rows)
		return rows

	def count(self, user: str) -> int:
		return len(self._rows(user, ["name"], 0))

	def _rows(self, user: str, fields: list, limit: int) -> list:
		"""Open requests at a level `user` holds now (chain.is_current_approver), never their own."""
		filters = {
			"docstatus": 0,
			REJECTED_FIELD: 0,
			chain.CURRENT_APPROVER_FIELD: user,
			chain.LEVEL_FIELD: (">", 0),
		}
		employee = get_session_employee(required=False)
		if employee:
			filters["employee"] = ("!=", employee)
		rows = frappe.get_all(
			self.doctype,
			filters=filters,
			fields=list(
				{*fields, "employee", chain.CURRENT_APPROVER_FIELD, chain.LEVEL_FIELD, chain.LEVELS_FIELD}
			),
			order_by="creation desc",
			limit_page_length=0,
		)
		rows = [r for r in rows if chain.is_current_approver(user, r, self.doctype)]
		return rows[:limit] if limit else rows

	def queue_row(self, row) -> dict:
		currency, precision = _money(row.company)
		return {
			"name": row.name,
			"kind": self.key,
			"title": _title(row),
			"employee_name": row.employee_name,
			"from_date": _date(row.custom_trip_start),
			"to_date": _date(row.custom_trip_end),
			"days": _days(row),
			"posting_date": date_str(getdate(row.creation)),
			"reason": row.custom_purpose or "",
			"amount": flt(row.custom_estimated_cost, precision),
			"advance_amount": flt(row.custom_advance_amount, precision),
			"currency": currency,
			"precision": precision,
			**level_summary(row, self.doctype, row.get(NAMES_KEY)),
		}

	def self_decision_blocked(self, doc, decision: str) -> bool:
		return is_applicant(doc)

	def decide(self, doc, decision: str, reason: str) -> None:
		"""Approve submits (the approval, and its advance), reject marks the draft rejected
		(future.hr.travel.request.decide)."""
		travel_request.decide(doc.name, decision, reason)

	# --- withdrawing

	def can_withdraw(self, doc, is_own: bool) -> bool:
		return False

	def withdraw(self, name: str, employee: str) -> dict:
		frappe.throw(_("A travel request cannot be withdrawn here. Ask your approver to reject it."))


def _levels(levels, steps: list[dict]) -> list[dict]:
	"""Each level: {level, label, approver, user_name, state} (TR-36), state as connect.progress.steps gives
	it (approved, rejected, current, waiting)."""
	steps = {s["level"]: s for s in steps} if levels else {}
	return [
		{
			"level": i,
			"label": _(label),
			"approver": user_ref(user),
			"user_name": (steps.get(i) or {}).get("name") or "",
			"state": (steps.get(i) or {}).get("status") or "",
		}
		for i, (user, label) in enumerate(levels, start=1)
	]


def share_names(rows: list) -> None:
	"""One lookup of the full names of every approver on the rows' stored levels, shared by the rows
	(NAMES_KEY) for level_summary: a queue costs the same whatever its length."""
	from future.mobile.connect import progress  # progress imports the kinds

	cache: dict = {}
	users = {user for row in rows for user, _label in (chain.parse_levels(row.get(chain.LEVELS_FIELD)) or [])}
	progress.prefetch_names(users, cache)
	for row in rows:
		row[NAMES_KEY] = cache


def level_summary(row, doctype: str, cache: dict | None = None) -> dict:
	"""What an approvals row of a request on its own levels shows (TR-36): `levels` [{label, user_name,
	state}] and the current level's `level_label`. `cache`: names shared across rows (share_names)."""
	from future.mobile.connect import progress  # progress imports the kinds

	cache = {} if cache is None else cache
	pending = progress.pending_with(row, doctype, cache)
	return {
		"levels": [
			{"label": s["label"], "user_name": s["name"], "state": s["status"]}
			for s in progress.steps(row, doctype, cache)
		],
		"level_label": pending["label"] if pending else "",
	}


def _title(row) -> str:
	route = " → ".join(c for c in (row.get("custom_from_city"), row.get("custom_to_city")) if c)
	return route or row.get("custom_purpose") or row.get("purpose_of_travel") or ""


def _date(value) -> str | None:
	return date_str(getdate(value)) if value else None


def _datetime(value) -> str | None:
	return get_datetime(value).strftime("%Y-%m-%d %H:%M:%S") if value else None


def _days(row) -> float | None:
	start, end = row.get("custom_trip_start"), row.get("custom_trip_end")
	if not start or not end:
		return None
	return date_diff(getdate(end), getdate(start)) + 1


def _money(company: str | None) -> tuple[str | None, int]:
	from future.mobile.kinds.expense import company_money

	return company_money(company)
