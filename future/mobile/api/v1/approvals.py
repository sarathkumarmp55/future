"""The approver's side of requests: the approval queue and its counts, a request's detail for
deciding, and the decision. Every endpoint takes the request kind (future.mobile.kinds) and dispatches
to it.

hr_api's identity check (`_authorise`, via the kind's `can_decide`) is the effective gate on
every endpoint; HRMS's own checks are not enough (for leave, see future.mobile.kinds.leave).

frappe's own permission checks still run when a decision is applied (submit, or for a workflow
read plus write/submit), and they can refuse a user hr_api accepts: a department approver the
request is not routed (so not shared) to, whose Employee User Permission hides other employees'
requests, or an HR user restricted by company. The actions offered (Kind.action_details) and
`act` therefore apply the same checks first, so the app never offers a decision frappe would
refuse.

When a Workflow is active on the kind's doctype, decisions are its action names and frappe's
workflow engine applies them; otherwise they are "approve" and "reject", applied by the kind.
Either way a request is decidable only while the kind says it is open (Kind.is_open)."""

import builtins

import frappe
from frappe import _
from frappe.model.workflow import get_transitions
from frappe.utils import get_datetime

from future.mobile.connect import chain
from future.mobile.kinds import KINDS, get_kind
from future.mobile.kinds.base import DECISIONS, frappe_allows, transition_allowed

MAX_REASON_LENGTH = 1000


@frappe.whitelist(methods=["GET"])
def queue(kind: str = "leave") -> builtins.list[dict]:
	"""Requests of one kind waiting for the session user's decision, newest first."""
	kind = get_kind(kind)
	return [kind.queue_row(r) for r in kind.queue(frappe.session.user)]


def count(kind: str = "leave") -> int:
	"""How many requests `queue(kind)` (the `list` endpoint) would return."""
	return get_kind(kind).count(frappe.session.user)


@frappe.whitelist(methods=["GET"])
def counts() -> dict[str, int]:
	"""{kind: queue length} for each kind the session user has a queue of (D9), in KINDS order;
	the app shows one Approvals segment per key, empty ones included.

	Administrator has none: it holds every role implicitly (frappe.get_roles), which is not being
	anyone's approver."""
	user = frappe.session.user
	if user == "Administrator":
		return {}
	return {key: count(key) for key, kind in KINDS.items() if kind.has_queue(user)}


@frappe.whitelist(methods=["GET"])
def get(kind: str, name: str) -> dict:
	"""A request's detail plus what the approver needs to decide: the kind's context (for leave,
	the balance and team overlaps) and the actions.

	`decidable_in_app` / `not_decidable_reason` (Plan 4 I1): False and the translated sentence for a
	request the app never decides (an expense claim with taxes, advances or a payment set: decide
	it in the desk); then `actions` and `action_details` are empty, so no app build offers a button
	act would refuse. True and None otherwise."""
	kind = get_kind(kind)
	doc = kind.load(name)
	_authorise(kind, doc)
	result = kind.detail(doc, is_own=False)
	result.update(kind.context(doc))
	not_decidable = kind.not_decidable_reason(doc)
	result["decidable_in_app"] = not not_decidable
	result["not_decidable_reason"] = not_decidable or None
	details = [] if not_decidable else kind.action_details(doc)
	# `actions` stays a list of bare action names for app builds already released;
	# `action_details` adds what newer builds need to render the buttons.
	result["actions"] = [d["action"] for d in details]
	result["action_details"] = details
	# What the approver is looking at, for act's expected_modified (newer app builds send it back).
	result["modified"] = _modified_str(doc.modified)
	return result


@frappe.whitelist(methods=["POST"])
def act(kind: str, name: str, decision: str, reason: str = "", expected_modified: str = "") -> dict:
	"""Approve or reject a request (or apply a workflow action) as its approver or HR.

	`expected_modified` (optional): the `modified` approvals.get returned. When given and the
	request has been saved since (the employee raised an amount, HR re-routed it ...), the decision
	is refused, so nobody decides on a stale view. App builds that do not send it decide as before."""
	kind = get_kind(kind)
	row = kind.load(name, for_update=True)
	_authorise(kind, row)
	if expected_modified:
		_check_unchanged(row, expected_modified)
	reason = (reason or "").strip()
	if len(reason) > MAX_REASON_LENGTH:
		frappe.throw(_("Reason is too long."))

	workflow = kind.workflow()
	if workflow:
		_act_by_workflow(kind, row, workflow, decision, reason)
	else:
		_act_directly(kind, row, decision, reason)

	row = kind.load(name)
	return {"name": name, "status": kind.status(row), "docstatus": row.docstatus}


def _act_directly(kind, row, decision: str, reason: str) -> None:
	"""No workflow: "approve" or "reject", applied through the approval chain (connect.chain.decide:
	a request in the chain moves to its next level or gets its final decision; any other request
	gets the kind's decision, as before) with the approver's own submit permission."""
	if decision not in DECISIONS:
		frappe.throw(_("Unsupported decision."))
	if decision == "reject" and not reason:
		frappe.throw(_("Please give a reason for rejecting."))
	_check_open(kind, row)
	if not frappe_allows(kind.doctype, row.name, "submit"):
		_deny_frappe_permission()
	_check_self_decision(kind, row, decision)
	chain.decide(frappe._dict(row, doctype=kind.doctype), decision, reason)


def _act_by_workflow(kind, row, workflow: str, decision: str, reason: str) -> None:
	"""Workflow active: `decision` is an action name; frappe enforces transitions and roles."""
	_check_open(kind, row)
	if not frappe_allows(kind.doctype, row.name, "read"):
		_deny_frappe_permission()
	doc = frappe.get_doc(kind.doctype, row.name)
	transition = next((t for t in get_transitions(doc) if t.action == decision), None)
	if transition and not transition_allowed(workflow, doc, transition):
		_deny_frappe_permission()
	rejection = bool(transition) and kind.is_rejection(workflow, transition)
	if rejection and not reason:
		frappe.throw(_("Please give a reason for rejecting."))
	_check_self_decision(kind, row, "reject" if rejection else "approve")
	# frappe's apply_workflow raises WorkflowTransitionError for an unknown action. The kind stores
	# the reason as its direct `decide` does (kinds.base.add_reason).
	kind.apply_workflow_action(doc, decision, rejection, reason)


def _modified_str(value) -> str | None:
	"""`modified` as approvals.get sends it: frappe's stored datetime, microseconds included."""
	return get_datetime(value).strftime("%Y-%m-%d %H:%M:%S.%f") if value else None


def _check_unchanged(row, expected) -> None:
	"""The locked request's `modified` is still what the caller saw (compared as datetimes, so a
	value without microseconds or with fewer digits still matches).

	`row` is act's kind.load(for_update=True): a locking read sees the latest committed row, while
	a plain read would answer from the transaction's REPEATABLE READ snapshot, which can predate
	the lock and so miss a save committed while act waited for it."""
	try:
		seen = get_datetime(expected) if isinstance(expected, str) else None
	except Exception:
		seen = None
	current = row.get("modified")
	if seen is None or not current or get_datetime(current) != seen:
		frappe.throw(_("This request has changed. Please review it again."))


def _check_open(kind, row) -> None:
	if not kind.is_open(row):
		frappe.throw(_("This request is no longer open."))


def _check_self_decision(kind, row, decision: str) -> None:
	if kind.self_decision_blocked(row, decision):
		frappe.throw(str(kind.self_decision_message), frappe.PermissionError)


def _deny_frappe_permission() -> None:
	frappe.throw(_("Your access does not allow you to decide this request."), frappe.PermissionError)


def _authorise(kind, doc) -> None:
	"""The effective gate (see the module docstring). Unknown names get the same answer, so
	names cannot be probed."""
	if not doc or not kind.can_decide(frappe.session.user, doc):
		frappe.throw(_("You are not the approver for this request."), frappe.PermissionError)


# Published as `future.mobile.api.v1.approvals.list`. Annotations here are evaluated lazily (PEP 649)
# against module globals, hence `builtins.list` in them.
list = queue
