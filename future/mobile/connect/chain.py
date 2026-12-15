"""Edfuture's approval chain: HR Admin (level 1) -> Team Lead (level 2) -> Reporting Manager (level 3).

The chain moves the request doctype's own approver field level by level, so HRMS's sharing, the
app's queue (routed to the approver field) and HRMS's notifications keep working as they do for a
single approver:

- Leave Application: `leave_approver`; Expense Claim: `expense_approver`;
- Attendance Request and Compensatory Leave Request have no approver in HRMS:
  `custom_current_approver` (connect.fields) is theirs, shared with submit like HRMS shares the
  others.

Who holds each level comes from the Employee: `custom_hr_admin`, `custom_team_lead` and the user of
`reports_to`. A level with nobody, or with the applicant, is skipped; one person at two levels
decides once (`approvers_for`).

The chain applies only to employees with chain data (an HR Admin or a Team Lead set): until the
client sends it, `approvers_for` is empty and the ported hr_api routing runs unchanged (the request
gets no `custom_approval_level`).

Every decision goes through `decide` (the app's approvals.act and the desk's buttons,
`decide_from_desk`). Approving below the last level moves the approver field to the next level and
tells the new approver as HRMS tells a new approver; approving at the last level is the ported
final decision (kind.decide); rejecting needs a reason and ends the chain. Each decision is kept in
`custom_approval_trail` (JSON list of {level, user, decision, at[, on_behalf_of]}).

The current approver decides; HR Manager / System Manager may decide on behalf of the current level
(the trail records who acted); nobody decides their own request. A desk save that approves below
the last level is refused (`validate`)."""

import json
from contextlib import contextmanager

import frappe
from frappe import _, bold
from frappe.model.document import Document
from frappe.utils import cint, now_datetime

from future.mobile.utils.approvers import SYSTEM_FLAGS, _shared

LEVEL_FIELD = "custom_approval_level"
TRAIL_FIELD = "custom_approval_trail"
CURRENT_APPROVER_FIELD = "custom_current_approver"
CLR_REJECTED_FIELD = "custom_rejected"
ATTENDANCE_REJECTED_FIELD = "hr_api_rejected"

APPROVER_FIELDS = {
	"Leave Application": "leave_approver",
	"Expense Claim": "expense_approver",
	"Attendance Request": CURRENT_APPROVER_FIELD,
	"Compensatory Leave Request": CURRENT_APPROVER_FIELD,
}
CHAIN_DOCTYPES = tuple(APPROVER_FIELDS)
# The levels in order: (Employee field, label). reports_to is an Employee; its user decides.
LEVELS = (
	("custom_hr_admin", "HR Admin"),
	("custom_team_lead", "Team Lead"),
	("reports_to", "Reporting Manager"),
)
# The Employee fields that make an employee's requests go through the chain.
CHAIN_DATA_FIELDS = ("custom_hr_admin", "custom_team_lead")
ON_BEHALF_ROLES = frozenset({"HR Manager", "System Manager"})
DECISIONS = ("Approve", "Reject")
REJECTED_COMMENT = "Request rejected"
_DECIDING = "connect_chain_deciding"
# The chain's own fields: only the chain writes them (validate).
CHAIN_OWN_FIELDS = (LEVEL_FIELD, TRAIL_FIELD, CURRENT_APPROVER_FIELD, CLR_REJECTED_FIELD)


# --- who decides


def levels(employee: str | None) -> list[tuple[str, str]]:
	"""[(user, label)] of `employee`'s chain in order: empty levels and the applicant's own user
	dropped, a user named at two levels kept once, at the LAST of them (labels joined), so the
	Reporting Manager stays the final authority. Empty when the employee has no chain data (neither
	HR Admin nor Team Lead)."""
	if not employee:
		return []
	row = frappe.db.get_value(
		"Employee", employee, ["user_id", "reports_to", *CHAIN_DATA_FIELDS], as_dict=True
	)
	if not row or not any(row.get(f) for f in CHAIN_DATA_FIELDS):
		return []
	result: list[list[str]] = []
	for field, label in LEVELS:
		user = row.get(field)
		if field == "reports_to":
			user = user and frappe.db.get_value("Employee", user, "user_id")
		if not user or user == row.user_id:
			continue
		existing = next((r for r in result if r[0] == user), None)
		if existing:
			result.remove(existing)
			label = f"{existing[1]} / {label}"
		result.append([user, label])
	return [(user, label) for user, label in result]


def approvers_for(employee: str | None) -> list[str]:
	"""The users who decide `employee`'s requests, level 1 first (see `levels`)."""
	return [user for user, _label in levels(employee)]


def first_approver(employee: str | None) -> str | None:
	approvers = approvers_for(employee)
	return approvers[0] if approvers else None


def approver_field(doctype: str) -> str:
	return APPROVER_FIELDS[doctype]


def level_of(doc, doctype: str | None = None) -> int:
	"""The request's chain level as STORED; 0 for a request outside the chain.

	`custom_approval_level` is permlevel 0 (read only in the form alone), so a Document being saved
	may carry any value: for an existing Document the value comes from its before-save copy or the
	database, never from the incoming doc. A new Document's value is the one `start` set in
	before_validate. A row (frappe._dict) is what was read from the database."""
	if (doctype or doc.get("doctype")) not in APPROVER_FIELDS:
		return 0
	# `_doc_before_save` is set from the start of a save until frappe drops it; after a save that
	# kept it (on_update hooks, the chain's own code after doc.save()) it still holds the value as
	# it was before that save. Callers after their own save read the database instead (a fresh
	# get_doc, as decide_from_desk / desk_state do).
	if isinstance(doc, Document) and not doc.is_new() and doc.name:
		before = doc.get_doc_before_save()
		if before is not None:
			return cint(before.get(LEVEL_FIELD))
		return cint(frappe.db.get_value(doc.doctype, doc.name, LEVEL_FIELD))
	value = doc.get(LEVEL_FIELD)
	if value is not None or isinstance(doc, Document) or (isinstance(doc, dict) and LEVEL_FIELD in doc):
		return cint(value)
	doctype = doctype or doc.get("doctype")
	if doctype not in APPROVER_FIELDS or not doc.get("name"):
		return 0
	return cint(frappe.db.get_value(doctype, doc.get("name"), LEVEL_FIELD))


def is_chain_doc(doc, doctype: str | None = None) -> bool:
	return level_of(doc, doctype) > 0


def applicant_user(doc) -> str | None:
	return (doc.get("employee") and frappe.db.get_value("Employee", doc.get("employee"), "user_id")) or None


def is_current_approver(user: str, doc, doctype: str) -> bool:
	"""`user` holds the request's current level: named in its approver field, still one of the
	employee's chain approvers, and not the applicant."""
	current = doc.get(approver_field(doctype))
	return (
		bool(user)
		and user == current
		and user != applicant_user(doc)
		and user in approvers_for(doc.get("employee"))
	)


def acts_on_behalf(user: str) -> bool:
	return bool(ON_BEHALF_ROLES.intersection(frappe.get_roles(user)))


def can_act(user: str, doc, doctype: str) -> bool:
	"""`user` may decide this chain request now: its current approver, or HR Manager / System
	Manager (with frappe's read on it) on the current level's behalf; never the applicant."""
	if not user or user == applicant_user(doc):
		return False
	if is_current_approver(user, doc, doctype):
		return True
	return acts_on_behalf(user) and bool(
		frappe.has_permission(doctype, "read", doc=doc.get("name") or None, user=user)
	)


def is_chain_approver(user: str) -> bool:
	"""`user` holds a level for some Active employee with chain data (the app's Approvals segments).
	One query; asked once per user within approvers.shared_approver_lookups (bootstrap)."""
	if not user or user == "Administrator":
		return False
	return _shared(("chain", user), lambda: _holds_a_level(user))


def _holds_a_level(user: str) -> bool:
	return bool(
		frappe.db.sql(
			"""select 1 from `tabEmployee` e
			where e.status = 'Active'
				and (ifnull(e.custom_hr_admin, '') != '' or ifnull(e.custom_team_lead, '') != '')
				and (
					e.custom_hr_admin = %(user)s
					or e.custom_team_lead = %(user)s
					or e.reports_to in (select m.name from `tabEmployee` m where m.user_id = %(user)s)
				)
			limit 1""",
			{"user": user},
		)
	)


# --- starting


def start(doc, method=None):
	"""doc_events hook (before_validate) on the chain doctypes: a new request of an employee with a
	chain goes to level 1. Nothing for an employee without one (the ported routing applies)."""
	if doc.doctype not in APPROVER_FIELDS or not (doc.is_new() or not doc.name):
		return
	chain = levels(doc.employee)
	if not chain:
		doc.set(LEVEL_FIELD, 0)
		return
	doc.set(approver_field(doc.doctype), chain[0][0])
	doc.set(LEVEL_FIELD, 1)
	doc.set(TRAIL_FIELD, "[]")


def after_insert(doc, method=None):
	"""doc_events hook (after_insert) for Attendance Request and Compensatory Leave Request: HRMS
	neither shares them with nor notifies an approver, so the chain does (Leave Application and
	Expense Claim: HRMS's own on_update share and after_insert notify_approver)."""
	if not is_chain_doc(doc) or approver_field(doc.doctype) != CURRENT_APPROVER_FIELD:
		return
	_share(doc, doc.get(CURRENT_APPROVER_FIELD))
	_notify_new_approver(doc)


# --- the desk guard


@contextmanager
def _deciding(doctype: str, name: str):
	"""Within the block, saves of this request are the chain's own (validate lets them through)."""
	key = (doctype, name)
	stack = frappe.flags.get(_DECIDING) or set()
	added = key not in stack
	stack.add(key)
	frappe.flags[_DECIDING] = stack
	try:
		yield
	finally:
		if added:
			stack.discard(key)


def _is_deciding(doc) -> bool:
	return (doc.doctype, doc.name) in (frappe.flags.get(_DECIDING) or set())


def validate(doc, method=None):
	"""doc_events hook (validate) on the chain doctypes. Outside the chain's own decisions:
	- the approver field of a chain request is the chain's (nobody re-routes it by hand);
	- approving (Leave status / Expense approval_status Approved, or submitting an Attendance
	  Request or Compensatory Leave Request) is refused below the last level, naming the level;
	- an approval or rejection at the last level comes from its approver or on their behalf
	  (HR Manager / System Manager), never the applicant, and is added to the trail."""
	if doc.is_new() or _is_deciding(doc):
		return
	# install / migrate / patch only: Administrator decides through the chain like anyone else.
	if any(frappe.flags.get(flag) for flag in SYSTEM_FLAGS):
		return
	before = doc.get_doc_before_save()
	if before is None:
		return
	in_chain = cint(before.get(LEVEL_FIELD)) > 0  # the stored level (level_of), never the incoming
	guarded = [f for f in CHAIN_OWN_FIELDS if doc.meta.has_field(f)]
	if in_chain and doc.doctype == "Attendance Request":
		guarded.append(ATTENDANCE_REJECTED_FIELD)
	if any(_differs(doc.get(f), before.get(f)) for f in guarded):
		frappe.throw(_("The approval level, trail and decision of a request are set by the approval chain."))
	if not in_chain:
		return
	field = approver_field(doc.doctype)
	if (doc.get(field) or None) != (before.get(field) or None):
		frappe.throw(_("The approver of this request is set by the approval chain."))

	decision = _desk_decision(doc, before)
	if not decision:
		return
	if decision == "Reject":
		frappe.throw(_("Use the Reject button to reject this request: a reason is required."))
	level, chain = level_of(doc), levels(doc.employee)
	if decision == "Approve" and level < len(chain):
		frappe.throw(_needs_level_message(level, chain))
	user = frappe.session.user
	if not can_act(user, doc, doc.doctype):
		frappe.throw(_("Only the current approver can decide this request."), frappe.PermissionError)
	doc.set(TRAIL_FIELD, _trail_with(doc, level, user, decision, chain))


def _differs(a, b) -> bool:
	"""Two stored values differ (None, "" and 0 are all empty)."""
	return (a or None) != (b or None)


def _desk_decision(doc, before) -> str | None:
	"""What this save decides, if anything: "Approve", "Reject" or None."""
	if doc.doctype == "Leave Application":
		changed = doc.status != before.status
		return {"Approved": "Approve", "Rejected": "Reject"}.get(doc.status) if changed else None
	if doc.doctype == "Expense Claim":
		new, old = doc.approval_status or "Draft", before.approval_status or "Draft"
		return {"Approved": "Approve", "Rejected": "Reject"}.get(new) if new != old else None
	# Attendance Request / Compensatory Leave Request: submitting approves.
	if cint(doc.docstatus) == 1 and cint(before.docstatus) == 0:
		return "Approve"
	return None


def _needs_level_message(level: int, chain) -> str:
	label = chain[level - 1][1] if 0 < level <= len(chain) else ""
	return _("This request needs approval at level {0} of {1} ({2}) before it can be approved.").format(
		level, len(chain), _(label)
	)


def block_rejected_submit(doc, method=None):
	"""doc_events hook (before_submit, Compensatory Leave Request): a request the chain rejected is
	never submitted (submitting grants the comp-off)."""
	if cint(doc.get(CLR_REJECTED_FIELD)):
		frappe.throw(_("This request was rejected and cannot be submitted."))


# --- deciding


def decide(doc, decision: str, reason: str = "") -> None:
	"""Apply `decision` ("Approve" / "Reject"; "approve" / "reject" accepted) to a request.

	Outside the chain (no `custom_approval_level`): the ported hr_api decision (kind.decide),
	unchanged. In the chain: the session user must be the current approver or act on their behalf
	(HR Manager / System Manager), never the applicant; the request must be open; a rejection needs
	a reason. Approving below the last level moves the request to the next level; approving at the
	last level, or rejecting, is the final HRMS decision."""
	decision = _normalise(decision)
	reason = (reason or "").strip()
	doctype, name = doc.get("doctype"), doc.get("name")
	if decision == "Reject" and not reason:
		frappe.throw(_("Please give a reason for rejecting."))
	kind = _kind(doctype)

	if not is_chain_doc(doc, doctype):
		if kind is None:
			frappe.throw(_("This request is not in an approval chain."))
		kind.decide(doc, decision.lower(), reason)
		return

	full = frappe.get_doc(doctype, name)
	if not _is_open(full):
		frappe.throw(_("This request is no longer open."))
	user = frappe.session.user
	if user == applicant_user(full):
		frappe.throw(_("You cannot decide your own request."), frappe.PermissionError)
	if not can_act(user, full, doctype):
		frappe.throw(_("You are not the approver for this request."), frappe.PermissionError)

	chain = levels(full.employee)
	level = min(max(level_of(full), 1), max(len(chain), 1))
	trail = _trail_with(full, level, user, decision, chain, reason)

	if decision == "Approve" and level < len(chain):
		_move_to_level(full, level + 1, chain, trail, reason)
		return

	with _deciding(doctype, name):
		if kind is not None:
			kind.decide(frappe._dict(name=name), decision.lower(), reason)
		else:
			_decide_comp_off(full, decision, reason)
	frappe.db.set_value(doctype, name, TRAIL_FIELD, trail, update_modified=False)


def _normalise(decision: str) -> str:
	value = (decision or "").strip().capitalize()
	if value not in DECISIONS:
		frappe.throw(_("Unsupported decision."))
	return value


def _kind(doctype: str):
	from future.mobile.kinds import kind_for_doctype

	return kind_for_doctype(doctype)


def _is_open(doc) -> bool:
	if doc.docstatus != 0:
		return False
	if doc.doctype == "Leave Application":
		return doc.status == "Open"
	if doc.doctype == "Expense Claim":
		return (doc.approval_status or "Draft") == "Draft"
	if doc.doctype == "Attendance Request":
		return not cint(doc.get(ATTENDANCE_REJECTED_FIELD))
	return not cint(doc.get(CLR_REJECTED_FIELD))


def _trail_with(doc, level: int, user: str, decision: str, chain, reason: str = "") -> str:
	try:
		trail = json.loads(doc.get(TRAIL_FIELD) or "[]")
	except ValueError:
		trail = []
	if not isinstance(trail, list):
		trail = []
	entry = {
		"level": level,
		"user": user,
		"decision": decision,
		"at": now_datetime().strftime("%Y-%m-%d %H:%M:%S"),
	}
	if reason:
		entry["reason"] = reason
	current = doc.get(approver_field(doc.doctype))
	if current and current != user:
		entry["on_behalf_of"] = current
	trail.append(entry)
	return json.dumps(trail)


def _move_to_level(doc, level: int, chain, trail: str, reason: str) -> None:
	"""Route the request to `level`'s approver. The save runs HRMS's on_update (Leave / Expense:
	share with the new approver; leave: its optional email); then the old approver's share goes,
	with the system's permissions (as HR's re-routing does, approvers._reroute), and the new
	approver is told as HRMS tells a new approver.

	The acting approver keeps their share during the save: HRMS's leave validate checks the session
	user's access to the employee's leave (validate_leave_access). HRMS's own unsharing in on_update
	would run with their permissions, which cannot delete a DocShare, so it is left to the chain
	(_hrms_sees_no_reroute)."""
	field = approver_field(doc.doctype)
	old, new = doc.get(field), chain[level - 1][0]
	doc.set(field, new)
	doc.set(LEVEL_FIELD, level)
	doc.set(TRAIL_FIELD, trail)
	doc.flags.ignore_permissions = True
	with _deciding(doc.doctype, doc.name), _hrms_sees_no_reroute(doc, field, new):
		doc.save(ignore_version=False)
	if old and old != new:
		frappe.share.remove(
			doc.doctype, doc.name, old, flags={"ignore_permissions": True, "ignore_share_permission": True}
		)
	if reason:
		doc.add_comment("Info", reason)
	if field == CURRENT_APPROVER_FIELD:
		_share(doc, new)
	_notify_new_approver(doc)
	from future.mobile.connect.progress import notify_applicant

	notify_applicant(doc, level - 1, chain)


@contextmanager
def _hrms_sees_no_reroute(doc, field: str, new: str):
	"""During the save, `get_doc_before_save()` answers with the approver already `new`, so HRMS's
	share_doc_with_approver does not unshare the old approver itself. frappe's Version row reads
	the real before-save copy (`_doc_before_save`), so the timeline still records the move."""
	copy = []

	def before():
		real = Document.get_doc_before_save(doc)
		if real is None or real.get(field) == new:
			return real
		if not copy:
			copy.append(frappe.get_doc(real.as_dict()))
			copy[0].set(field, new)
		return copy[0]

	doc.get_doc_before_save = before
	try:
		yield
	finally:
		del doc.get_doc_before_save


def _share(doc, user: str | None) -> None:
	"""Share with submit, as HRMS shares a Leave Application with its approver
	(hrms.hr.utils.share_doc_with_approver), unless the user may submit it already."""
	if user and not frappe.has_permission(doc.doctype, "submit", doc=doc.name, user=user):
		frappe.share.add_docshare(
			doc.doctype,
			doc.name,
			user,
			submit=1,
			flags={"ignore_share_permission": True, "ignore_permissions": True},
		)


def _notify_new_approver(doc) -> None:
	"""The new approver hears of the request as HRMS tells a new approver
	(PWANotificationsMixin.notify_approver: the same PWA Notification and message)."""
	if hasattr(doc, "notify_approver"):
		doc.notify_approver()
		return
	to_user = doc.get(approver_field(doc.doctype))
	from_user = applicant_user(doc)
	if not to_user or to_user == from_user:
		return
	frappe.get_doc(
		{
			"doctype": "PWA Notification",
			"from_user": from_user or frappe.session.user,
			"to_user": to_user,
			"message": f"{bold(doc.employee_name)} raised a new {bold(doc.doctype)} for approval: {doc.name}",
			"reference_document_type": doc.doctype,
			"reference_document_name": doc.name,
		}
	).insert(ignore_permissions=True)


def _decide_comp_off(doc, decision: str, reason: str) -> None:
	"""Compensatory Leave Request (no app kind): approving submits it (HRMS grants the comp-off),
	with the approver's own permissions (the chain shared it with submit); rejecting marks it
	rejected without submitting, as the app rejects an Attendance Request."""
	if decision == "Approve":
		doc.submit()
	else:
		doc.db_set(CLR_REJECTED_FIELD, 1)
		doc.add_comment("Info", REJECTED_COMMENT)
	if reason:
		doc.add_comment("Comment" if decision == "Reject" else "Info", reason)
	from future.mobile.kinds.attendance import notify_decision

	notify_decision(doc, "Approved" if decision == "Approve" else "Rejected")


# --- re-pointing open requests after an Employee's levels change

# The Employee fields whose change can move an open chain request to someone else.
LEVEL_SOURCE_FIELDS = ("custom_hr_admin", "custom_team_lead", "reports_to")
# An open request, per doctype (as `_is_open`).
OPEN_FILTERS = {
	"Leave Application": {"docstatus": 0, "status": "Open"},
	"Expense Claim": {"docstatus": 0, "approval_status": "Draft"},
	"Attendance Request": {"docstatus": 0, ATTENDANCE_REJECTED_FIELD: 0},
	"Compensatory Leave Request": {"docstatus": 0, CLR_REJECTED_FIELD: 0},
}
REPOINTED_COMMENT = "Re-routed to the employee's current approver for this level"
REPOINT_SAVEPOINT = "connect_chain_repoint"


def repoint_after_employee_change(doc, method=None):
	"""doc_events hook (Employee, on_update): when HR changes an employee's HR Admin, Team Lead or
	reports_to (HR-only fields: approvers.validate_employee_routing), each of the employee's open
	chain requests goes to whoever now holds its level (repoint_open_requests)."""
	if any(doc.has_value_changed(f) for f in LEVEL_SOURCE_FIELDS):
		repoint_open_requests(doc.name)


def repoint_open_requests(employee: str) -> dict[str, list[str]]:
	"""Re-point `employee`'s open chain requests to the chain as it is now, by who has decided
	(`_next_approver`), never by level number; the ported hr_api routing (level 0, the doctype's
	default approver) when the employee has no chain left. The approver field, share
	and the new approver's notification as on a level move. Each request is isolated (savepoint): one
	that cannot be saved is logged and reported in "failed", the others still move."""
	result = {"moved": [], "failed": []}
	chain = levels(employee)
	for doctype, filters in OPEN_FILTERS.items():
		names = frappe.get_all(
			doctype, filters={**filters, "employee": employee, LEVEL_FIELD: (">", 0)}, pluck="name"
		)
		for name in names:
			frappe.db.savepoint(REPOINT_SAVEPOINT)
			try:
				moved = _repoint(frappe.get_doc(doctype, name), chain)
			except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
				raise
			except Exception:
				frappe.db.rollback(save_point=REPOINT_SAVEPOINT)
				frappe.log_error(
					title=f"Future Connect: could not re-point {doctype} {name}",
					reference_doctype=doctype,
					reference_name=name,
				)
				result["failed"].append(name)
			else:
				if moved:
					result["moved"].append(name)
	if result["failed"]:
		frappe.msgprint(
			_("These requests could not be moved to the employee's current approvers: {0}. See the Error Log.").format(
				", ".join(result["failed"])
			),
			indicator="orange",
		)
	return result


def _repoint(doc, chain) -> bool:
	field = approver_field(doc.doctype)
	old = doc.get(field)
	if chain:
		new = _next_approver(doc, [user for user, _label in chain], old)
		level = [user for user, _label in chain].index(new) + 1
	else:
		level, new = 0, _ported_default_approver(doc)
	if new == old and level == level_of(doc):
		return False
	doc.set(field, new)
	doc.set(LEVEL_FIELD, level)
	doc.flags.ignore_permissions = True
	with _deciding(doc.doctype, doc.name), _hrms_sees_no_reroute(doc, field, new):
		doc.save(ignore_version=False)
	if old and old != new:
		frappe.share.remove(
			doc.doctype, doc.name, old, flags={"ignore_permissions": True, "ignore_share_permission": True}
		)
	doc.add_comment("Info", REPOINTED_COMMENT)
	if new and new != old:
		if field == CURRENT_APPROVER_FIELD:
			_share(doc, new)
		_notify_new_approver(doc)
	return True


def _next_approver(doc, users: list[str], current: str | None) -> str:
	"""Who a re-pointed request waits for: its current approver while still in the chain (a level
	added before them is not asked: the request is past it); otherwise the first approver of the
	new chain who has not approved it yet (the trail); when all of them have, the last one, for
	the final decision (a request is never approved by re-pointing)."""
	if current in users:
		return current
	approved = _approved_by(doc)
	return next((user for user in users if user not in approved), users[-1])


def _approved_by(doc) -> set[str]:
	"""The approvers whose level this request has passed: each Approve in the trail counts for the
	approver it was given for (`on_behalf_of` when HR acted for them)."""
	try:
		trail = json.loads(doc.get(TRAIL_FIELD) or "[]")
	except ValueError:
		return set()
	return {
		t.get("on_behalf_of") or t.get("user")
		for t in trail
		if isinstance(t, dict) and t.get("decision") == "Approve"
	}


def _ported_default_approver(doc) -> str | None:
	"""Who the ported hr_api routing sends a request to when the employee has no chain left."""
	from future.mobile.utils.approvers import (
		default_expense_approver,
		default_leave_approver,
	)

	if doc.doctype == "Leave Application":
		return default_leave_approver(doc.employee)
	if doc.doctype == "Expense Claim":
		return default_expense_approver(doc.employee)
	return None


# --- the desk


@frappe.whitelist(methods=["POST"])
def decide_from_desk(
	doctype: str, name: str, decision: str, reason: str = "", expected_modified: str = ""
) -> dict:
	"""The desk form's Approve / Reject buttons (public/js/connect_chain.js).

	As the app's approvals.act: the request row is locked (two approvers clicking at once decide
	one after the other, the second against the first's result), and when `expected_modified` (the
	form's `modified`) is given, a request saved since is refused."""
	from future.mobile.api.v1.approvals import _check_unchanged

	if doctype not in APPROVER_FIELDS:
		frappe.throw(_("Unsupported request type."))
	if not frappe.db.exists(doctype, name) or not frappe.has_permission(doctype, "read", doc=name):
		frappe.throw(_("You are not the approver for this request."), frappe.PermissionError)
	row = frappe.db.get_value(doctype, name, ["name", "modified"], as_dict=True, for_update=True)
	if expected_modified:
		_check_unchanged(row, expected_modified)
	doc = frappe.get_doc(doctype, name)
	if not is_chain_doc(doc):
		frappe.throw(_("This request is not in an approval chain."))
	decide(doc, decision, reason)
	return desk_state(frappe.get_doc(doctype, name))


def desk_state(doc) -> dict:
	"""What the desk form shows: {level, levels, label, approver, can_act, open}."""
	chain = levels(doc.employee)
	level = level_of(doc)
	user = frappe.session.user
	is_open = _is_open(doc)
	return {
		"level": level,
		"levels": len(chain),
		"label": _(chain[level - 1][1]) if 0 < level <= len(chain) else "",
		"approver": doc.get(approver_field(doc.doctype)),
		"open": is_open,
		"can_act": is_open and level > 0 and can_act(user, doc, doc.doctype),
	}


def set_desk_onload(doc, method=None):
	"""doc_events hook (onload) on the chain doctypes: the chain's state for the desk form."""
	if doc.is_new() or not is_chain_doc(doc):
		return
	doc.set_onload("connect_chain", desk_state(doc))
