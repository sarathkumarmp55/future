"""The session employee's requests ("my requests"), a request's detail with its timeline, and
withdrawing one. Every endpoint takes the request kind (future.mobile.kinds) and dispatches to it."""

import frappe
from frappe import _
from frappe.utils import cint

from future.mobile.connect import chain, progress
from future.mobile.kinds import get_kind
from future.mobile.utils.session import get_session_employee

# The one status vocabulary of every kind (D7).
STATUSES = ("Open", "Approved", "Rejected", "Cancelled")
DEFAULT_PAGE_LENGTH = 20
MAX_PAGE_LENGTH = 100


@frappe.whitelist(methods=["GET"])
def mine(
	kind: str = "leave",
	status: str | None = None,
	start: int = 0,
	page_length: int = DEFAULT_PAGE_LENGTH,
) -> list[dict]:
	"""The session employee's own requests of one kind, newest first:
	{name, kind, title, from_date, to_date|None, days|None, status, posting_date,
	pending_with: {name, label, level, of} | None (None unless open)}."""
	kind = get_kind(kind)
	employee = get_session_employee()
	if not kind.in_my_requests:
		return []
	filters, or_filters = {"employee": employee}, None
	if status:
		if status not in STATUSES:
			frappe.throw(_("Unsupported request status."))
		filters.update(kind.status_filters(status))
		or_filters = kind.status_or_filters(status)
	rows = frappe.get_all(
		kind.doctype,
		filters=filters,
		or_filters=or_filters,
		fields=[*kind.summary_query_fields(), *progress.extra_fields(kind.doctype)],
		order_by=kind.summary_order_by,
		limit_start=max(cint(start), 0),
		limit_page_length=_page_length(page_length),
	)
	kind.prefetch_summaries(rows)
	cache: dict = {}
	field = progress.approver_field(kind.doctype)
	users = [r.get(field) for r in rows if field]
	if kind.doctype in chain.APPROVER_FIELDS:
		users += [user for user, _label in chain.levels(employee)]
	progress.prefetch_names(users, cache)
	return [{**kind.summary(r), "pending_with": progress.pending_with(r, kind.doctype, cache)} for r in rows]


@frappe.whitelist(methods=["GET"])
def get(kind: str, name: str) -> dict:
	"""A request's detail and timeline, for its employee, an approver who may decide it, or HR.

	`withdraw_removes` tells the app whether withdrawing deletes the request (the confirmation
	says so) rather than cancelling it."""
	kind = get_kind(kind)
	doc = kind.load(name)
	employee_user = doc and frappe.db.get_value("Employee", doc.employee, "user_id")
	user = frappe.session.user
	if not doc or not (user == employee_user or kind.can_decide(user, doc)):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if user == employee_user and not kind.employee_detail:
		frappe.throw(_("Open your resignation from Me → Resignation."), frappe.PermissionError)
	result = kind.detail(doc, is_own=user == employee_user)
	result["withdraw_removes"] = kind.withdraw_removes
	result["progress"] = progress.steps(doc, kind.doctype)
	return result


@frappe.whitelist(methods=["POST"])
def withdraw(kind: str, name: str) -> dict:
	"""Withdraw the session employee's own open request: {name, status, removed}. `removed`: the
	request was deleted (its detail is gone) rather than cancelled."""
	return get_kind(kind).withdraw(name, get_session_employee())


def _page_length(page_length) -> int:
	try:
		page_length = int(page_length)
	except (TypeError, ValueError):
		return DEFAULT_PAGE_LENGTH
	return min(max(page_length, 1), MAX_PAGE_LENGTH)
