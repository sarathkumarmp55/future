"""Edfuture's approval chain: Approval Level 1 -> 2 -> 3 -> 4 -> Reporting Manager.

The chain moves the request doctype's own approver field level by level, so HRMS's sharing, the
app's queue (routed to the approver field) and HRMS's notifications keep working as they do for a
single approver:

- Leave Application: `leave_approver`; Expense Claim: `expense_approver`;
- Attendance Request and Compensatory Leave Request have no approver in HRMS:
  `custom_current_approver` (connect.fields) is theirs, shared with submit like HRMS shares the
  others.

Who holds each level comes from the Employee: `custom_approval_level_1` .. `_4` (Employees) and
`reports_to`; each level is decided by that employee's login (user_id). A level with nobody, with an
employee who has no login, or with the applicant, is skipped; one person at two levels decides once
(`approvers_for`). The level names shown are Future Connect Settings' (chain_level_N_label).

The chain applies only to employees with chain data (any of levels 1-4 set; or, with Future Connect
Settings' chain_reporting_manager_only on, a Reporting Manager alone): for the others
`approvers_for` is empty and the ported hr_api routing runs unchanged (the request gets no
`custom_approval_level`).

The final decision is told to the holders of Future Connect Settings' chain_inform_role (HR, for
information only) by a system notification (`_inform_final`).

Every decision goes through `decide` (the app's approvals.act and the desk's buttons,
`decide_from_desk`). Approving below the last level moves the approver field to the next level and
tells the new approver as HRMS tells a new approver; approving at the last level is the ported
final decision (kind.decide); rejecting needs a reason and ends the chain. Each decision is kept in
`custom_approval_trail` (JSON list of {level, user, decision, at[, on_behalf_of]}).

The current approver decides; HR Manager / System Manager may decide on behalf of the current level
(the trail records who acted); nobody decides their own request. A desk save that approves below
the last level is refused (`validate`).

A request may carry its own level list (`custom_approval_levels`, JSON [[user, label], ...]; Expense
Claim and Travel Request): the travel approval matrix's levels (future.hr.travel.routing, TR-16..TR-20).
A Travel Request has no other route (STORED_ONLY, TR-28): with the policy off, or with nobody on its
levels, it stays outside the chain (level 0) and is stock HRMS (future.hr.travel.request). Every path reads the request's levels through `doc_levels`: the stored list when there is
one, else the employee's chain (`levels`). The list is the server's:
- stored when a new Expense Claim with a travel line, or a new Travel Request, starts while the travel
  policy is on (`start`), for every employee, chain data or not; never with the policy off, nor for a
  claim without travel lines;
- recomputed on every save while nobody has decided yet (lines change): the request goes back to level 1
  of the new list, or to the employee's chain / the ported routing when it has no travel line left
  (`_refresh_levels`); after the first decision it only grows (new levels after the existing ones);
- never changed by re-pointing after an Employee change, nor by the chain's own saves;
- with the policy switched off later, a list already stored on an open request is still honoured.
The decision that completes a stored list on an Expense Claim approves its policy exceptions
(future.hr.travel.claim.final_approval, TR-19)."""

import json
from contextlib import contextmanager, nullcontext

import frappe
from frappe import _, bold
from frappe.model.document import Document
from frappe.utils import cint, now_datetime

from future.mobile.utils.approvers import SYSTEM_FLAGS, _shared

LEVEL_FIELD = "custom_approval_level"
TRAIL_FIELD = "custom_approval_trail"
LEVELS_FIELD = "custom_approval_levels"
CURRENT_APPROVER_FIELD = "custom_current_approver"
CLR_REJECTED_FIELD = "custom_rejected"
ATTENDANCE_REJECTED_FIELD = "hr_api_rejected"

APPROVER_FIELDS = {
	"Leave Application": "leave_approver",
	"Expense Claim": "expense_approver",
	"Attendance Request": CURRENT_APPROVER_FIELD,
	"Compensatory Leave Request": CURRENT_APPROVER_FIELD,
	# Travel policy (future.hr.travel.request): only ever routed by its stored travel levels.
	"Travel Request": CURRENT_APPROVER_FIELD,
}
CHAIN_DOCTYPES = tuple(APPROVER_FIELDS)
# Doctypes routed only by a stored level list, never by the employee's chain (TR-28).
STORED_ONLY = frozenset({"Travel Request"})
# The levels in order: Employee fields naming an Employee, whose user decides. Labels: level_labels().
CHAIN_DATA_FIELDS = tuple(f"custom_approval_level_{n}" for n in range(1, 5))
LEVEL_FIELDS = (*CHAIN_DATA_FIELDS, "reports_to")
DEFAULT_LABELS = (*(f"Approval Level {n}" for n in range(1, 5)), "Reporting Manager")
LABEL_SETTINGS = (*(f"chain_level_{n}_label" for n in range(1, 5)), "chain_reporting_manager_label")
INFORM_ROLE_SETTING = "chain_inform_role"
RM_ONLY_SETTING = "chain_reporting_manager_only"
INFORMED_SUBJECT = "{0} {1} of {2} was {3}"
ON_BEHALF_ROLES = frozenset({"HR Manager", "System Manager"})
DECISIONS = ("Approve", "Reject")
REJECTED_COMMENT = "Request rejected"
_DECIDING = "connect_chain_deciding"
# frappe.flags: {(doctype, name): previous approver} of requests whose levels `_refresh_levels` changed in
# the save under way (finish_reroute completes the move after it).
_REROUTED = "connect_chain_rerouted"
# The chain's own fields: only the chain writes them (validate).
CHAIN_OWN_FIELDS = (LEVEL_FIELD, TRAIL_FIELD, CURRENT_APPROVER_FIELD, CLR_REJECTED_FIELD, LEVELS_FIELD)
REROUTED_LEVELS_COMMENT = "Re-routed: the approval levels of this request changed with its lines"
EXCEPTION_BUTTON_MESSAGE = (
	"Use the Approve button to approve this claim: approving it approves its policy exceptions."
)


# --- who decides


def levels(employee: str | None) -> list[tuple[str, str]]:
	"""[(user, label)] of `employee`'s chain in order: empty levels and the applicant's own user
	dropped, a user named at two levels kept once, at the LAST of them (labels joined), so the
	Reporting Manager stays the final authority. Empty when the employee has no chain data (neither
	HR Admin nor Team Lead)."""
	if not employee:
		return []
	row = frappe.db.get_value("Employee", employee, ["user_id", *LEVEL_FIELDS], as_dict=True)
	if not row or not any(row.get(f) for f in _data_fields()):
		return []
	result: list[list[str]] = []
	for field, label in zip(LEVEL_FIELDS, level_labels(), strict=True):
		holder = row.get(field)
		user = holder and frappe.db.get_value("Employee", holder, "user_id")
		if not user or user == row.user_id:
			continue
		existing = next((r for r in result if r[0] == user), None)
		if existing:
			result.remove(existing)
			label = f"{existing[1]} / {label}"
		result.append([user, label])
	return [(user, label) for user, label in result]


def _data_fields() -> tuple[str, ...]:
	"""The Employee fields that put an employee's requests in the chain: levels 1-4, and reports_to when
	chain_reporting_manager_only is on (then a request of an employee with only a Reporting Manager goes to
	them through the chain)."""
	from future.mobile.connect.context import get_settings

	if cint(get_settings().get(RM_ONLY_SETTING)):
		return (*CHAIN_DATA_FIELDS, "reports_to")
	return CHAIN_DATA_FIELDS


def level_labels() -> tuple[str, ...]:
	"""The names of levels 1-4 and the Reporting Manager level (Future Connect Settings, else defaults)."""
	from future.mobile.connect.context import get_settings

	conf = get_settings()
	return tuple(
		(conf.get(field) or "").strip() or default
		for field, default in zip(LABEL_SETTINGS, DEFAULT_LABELS, strict=True)
	)


def has_stored_levels(doctype: str | None) -> bool:
	"""The doctype can carry its own level list (the field exists on this site)."""
	return doctype in APPROVER_FIELDS and frappe.get_meta(doctype).has_field(LEVELS_FIELD)


def parse_levels(value) -> list[tuple[str, str]] | None:
	"""A stored level list as [(user, label)]; None when there is none (or it cannot be read)."""
	if not value:
		return None
	try:
		rows = json.loads(value) if isinstance(value, str) else value
	except ValueError:
		return None
	if not isinstance(rows, list):
		return None
	result = [
		(str(r[0]), str(r[1] or "")) for r in rows if isinstance(r, list | tuple) and len(r) == 2 and r[0]
	]
	return result or None


def dump_levels(chain) -> str | None:
	return json.dumps([[user, label] for user, label in chain]) if chain else None


def stored_levels(doc, doctype: str | None = None) -> list[tuple[str, str]] | None:
	"""The request's own level list AS STORED (as level_of reads the level): for an existing Document from
	its before-save copy or the database, never the incoming value; a new Document's is what `start` set;
	a row (frappe._dict) carries it or is read from the database. None when it has none."""
	doctype = doctype or doc.get("doctype")
	if not has_stored_levels(doctype):
		return None
	if isinstance(doc, Document) and not doc.is_new() and doc.name:
		before = doc.get_doc_before_save()
		if before is not None:
			return parse_levels(before.get(LEVELS_FIELD))
		return parse_levels(frappe.db.get_value(doctype, doc.name, LEVELS_FIELD))
	if isinstance(doc, Document) or LEVELS_FIELD in doc:
		return parse_levels(doc.get(LEVELS_FIELD))
	if not doc.get("name"):
		return None
	return parse_levels(frappe.db.get_value(doctype, doc.get("name"), LEVELS_FIELD))


def doc_levels(doc, doctype: str | None = None) -> list[tuple[str, str]]:
	"""[(user, label)] of the request's levels: its stored list (the travel matrix), else the employee's
	chain (`levels`); a Travel Request has only its stored list (STORED_ONLY)."""
	return stored_levels(doc, doctype) or _employee_levels(doc, doctype)


def _employee_levels(doc, doctype: str | None = None) -> list[tuple[str, str]]:
	"""The employee's chain for a request without a stored list; none for a STORED_ONLY doctype."""
	if (doctype or doc.get("doctype")) in STORED_ONLY:
		return []
	return levels(doc.get("employee"))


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
	request's approvers (doc_levels), and not the applicant."""
	current = doc.get(approver_field(doctype))
	return (
		bool(user)
		and user == current
		and user != applicant_user(doc)
		and user in [u for u, _label in doc_levels(doc, doctype)]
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
	"""`user` holds a level for some Active employee with chain data, or is the current approver of an
	open request with its own level list (TR-20) (the app's Approvals segments). One query each; asked
	once per user within approvers.shared_approver_lookups (bootstrap)."""
	if not user or user == "Administrator":
		return False
	return _shared(("chain", user), lambda: _holds_a_level(user))


def _holds_a_level(user: str) -> bool:
	"""One query: `user` holds a level of an Active employee with chain data, or is the current approver of
	an open Expense Claim routed by its own level list (TR-20; the stored-level part only where the field
	exists). One query keeps bootstrap as cheap as before the travel policy."""
	mine = "(select m.name from `tabEmployee` m where m.user_id = %(user)s)"
	has_data = " or ".join(f"ifnull(e.{f}, '') != ''" for f in _data_fields())
	holds = " or ".join(f"e.{f} in {mine}" for f in LEVEL_FIELDS)
	stored = ""
	if has_stored_levels("Expense Claim"):
		stored = f"""
			or exists(
				select 1 from `tabExpense Claim` c
				where c.docstatus = 0 and c.approval_status = 'Draft' and c.expense_approver = %(user)s
					and c.{LEVEL_FIELD} > 0 and ifnull(c.{LEVELS_FIELD}, '') != ''
			)"""
	return bool(
		frappe.db.sql(
			f"""select 1 from (select 1) one
			where exists(
				select 1 from `tabEmployee` e
				where e.status = 'Active'
					and ({has_data})
					and ({holds})
			){stored}
			limit 1""",
			{"user": user},
		)
	)


# --- starting


def start(doc, method=None):
	"""doc_events hook (before_validate) on the chain doctypes: a new request of an employee with a
	chain goes to level 1. Nothing for an employee without one (the ported routing applies).

	A new Expense Claim with a travel line while the travel policy is on goes to level 1 of its travel
	levels, stored on it (runs after future.hr.travel.claim.before_validate has priced its lines). An
	existing request's travel levels follow its lines (`_refresh_levels`)."""
	if doc.doctype not in APPROVER_FIELDS:
		return
	if not (doc.is_new() or not doc.name):
		_refresh_levels(doc)
		return
	travel = _travel_levels(doc)
	if has_stored_levels(doc.doctype):
		doc.set(LEVELS_FIELD, dump_levels(travel))  # the server's, never the client's
	chain = travel or _employee_levels(doc)
	if not chain:
		doc.set(LEVEL_FIELD, 0)
		return
	doc.set(approver_field(doc.doctype), chain[0][0])
	doc.set(LEVEL_FIELD, 1)
	doc.set(TRAIL_FIELD, "[]")


def _travel_levels(doc) -> list[tuple[str, str]] | None:
	"""The travel matrix's levels of a travel claim or a Travel Request while the policy is on
	(routing.travel_levels); None for any other request. The levels nobody holds go on doc.flags for
	routing.note_missing_levels."""
	if doc.doctype not in ("Expense Claim", "Travel Request") or not has_stored_levels(doc.doctype):
		return None
	from future.hr.travel import routing

	if not routing.is_travel_doc(doc):
		return None
	missing: list[str] = []
	result = routing.travel_levels(doc, missing)
	doc.flags[routing.MISSING_FLAG] = missing
	return result or None


def _refresh_levels(doc) -> None:
	"""Before an existing request's save: its stored list is the server's (the client's value never
	counts). While the travel policy is on and the request is open and not in one of the chain's own
	saves, its travel levels follow its lines (TR-17):
	- nobody has decided yet: level 1 of the new list; with no travel line left, the employee's chain
	  (level 1) or the ported routing (level 0), as a new request would go;
	- after a decision: levels the lines now need are added after the existing ones, never removed or
	  reordered; the request stays where it is.
	A changed route is completed after the save (finish_reroute)."""
	if not has_stored_levels(doc.doctype) or _is_deciding(doc):
		return
	# A route left over from an earlier save of this request that failed before finish_reroute: gone.
	(frappe.flags.get(_REROUTED) or {}).pop((doc.doctype, doc.name), None)
	doc.__dict__.pop("get_doc_before_save", None)
	before = doc.get_doc_before_save()
	if before is None:
		return
	doc.set(LEVELS_FIELD, before.get(LEVELS_FIELD))
	if any(frappe.flags.get(flag) for flag in SYSTEM_FLAGS) or not (_is_open(doc) and _is_open(before)):
		return
	from future.hr.travel.policy import enabled

	if not enabled():
		return  # a list stored while it was on is still honoured
	travel = _travel_levels(doc) or []
	stored = parse_levels(before.get(LEVELS_FIELD)) or []
	field = approver_field(doc.doctype)
	if not _trail_of(before):
		if travel:
			new_levels, level, approver = travel, 1, travel[0][0]
		elif stored:
			chain = _employee_levels(doc)
			new_levels = None
			level, approver = (1, chain[0][0]) if chain else (0, _ported_default_approver(doc))
		else:
			return
	else:
		base = stored or (_employee_levels(doc) if cint(before.get(LEVEL_FIELD)) > 0 else [])
		if not base:
			return
		users = {user for user, _label in base}
		added = [(user, label) for user, label in travel if user not in users]
		if not added:
			return
		new_levels, level, approver = base + added, cint(before.get(LEVEL_FIELD)), before.get(field)
	_reroute(doc, before, dump_levels(new_levels), level, approver)


def _trail_of(doc) -> list:
	try:
		trail = json.loads(doc.get(TRAIL_FIELD) or "[]")
	except ValueError:
		return []
	return trail if isinstance(trail, list) else []


def _reroute(doc, before, value: str | None, level: int, approver: str | None) -> None:
	"""Set the request's levels, level and approver in this save. For the rest of the save its
	before-save copy answers with them already set (as _hrms_sees_no_reroute), so `validate` sees no
	hand-made route change and HRMS's on_update does not unshare the old approver with the saving
	user's permissions; finish_reroute does that after the save."""
	field = approver_field(doc.doctype)
	routed = {LEVELS_FIELD: value, LEVEL_FIELD: level, field: approver}
	if all(_same(before.get(f), v) for f, v in routed.items()):
		return
	doc.update(routed)
	copy = frappe.get_doc(before.as_dict())
	copy.update(routed)
	real = Document.get_doc_before_save(doc)

	def before_save_copy():
		# this save's before-save copy only: a later save (after this one failed) loads its own
		current = Document.get_doc_before_save(doc)
		return copy if current is real else current

	doc.get_doc_before_save = before_save_copy
	rerouted = frappe.flags.get(_REROUTED) or {}
	rerouted[(doc.doctype, doc.name)] = before.get(field)  # this save's route, never an older one
	frappe.flags[_REROUTED] = rerouted


def _same(a, b) -> bool:
	if isinstance(a, int) or isinstance(b, int):
		return cint(a) == cint(b)
	return (a or None) == (b or None)


def finish_reroute(doc, method=None):
	"""doc_events hook (on_update, Expense Claim): after a save `_refresh_levels` re-routed, the old
	approver's share goes (with the system's permissions, as on a level move) and the new approver is
	told as HRMS tells a new approver (HRMS's on_update has shared it with them).

	Removing the old approver's share whoever added it is what HRMS itself does on every approver
	change (hrms.hr.utils.share_doc_with_approver removes the before-save approver's share
	unconditionally), and what the chain's level moves and re-pointing do (_move_to_level, _repoint):
	the share is how an approver reaches a claim routed to them, and they no longer hold it. Only
	the old approver's own share goes; shares with anyone else are untouched. The chain only does it
	here because HRMS's own removal would run with the saving employee's permissions, which cannot
	delete a DocShare (_reroute hides the change from it)."""
	rerouted = frappe.flags.get(_REROUTED) or {}
	key = (doc.doctype, doc.name)
	if key not in rerouted:
		return
	old = rerouted.pop(key)
	doc.__dict__.pop("get_doc_before_save", None)
	field = approver_field(doc.doctype)
	new = doc.get(field)
	if not new or new == old:
		return
	if old:
		frappe.share.remove(
			doc.doctype, doc.name, old, flags={"ignore_permissions": True, "ignore_share_permission": True}
		)
	if field == CURRENT_APPROVER_FIELD:
		_share(doc, new)
	doc.add_comment("Info", REROUTED_LEVELS_COMMENT)
	_notify_new_approver(doc)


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


def is_deciding(doc) -> bool:
	"""The save under way is one of the chain's own (a level move, a re-point, the final decision)."""
	return _is_deciding(doc)


def trail_of(doc) -> list:
	"""The request's approval trail as a list (empty when there is none or it cannot be read)."""
	return _trail_of(doc)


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
	level, chain = level_of(doc), doc_levels(doc)
	if decision == "Approve" and level < len(chain):
		frappe.throw(_needs_level_message(level, chain))
	if decision == "Approve" and _approves_exceptions(doc):
		frappe.throw(_(EXCEPTION_BUTTON_MESSAGE))
	user = frappe.session.user
	if not can_act(user, doc, doc.doctype):
		frappe.throw(_("Only the current approver can decide this request."), frappe.PermissionError)
	doc.set(TRAIL_FIELD, _trail_with(doc, level, user, decision, chain))


def _approves_exceptions(doc) -> bool:
	"""The final approval of this request approves policy exceptions (TR-19): a travel claim routed by
	its own level list, the policy on, with exceptions to approve. Only through `decide`."""
	if doc.doctype != "Expense Claim" or not stored_levels(doc):
		return False
	from future.hr.travel import claim
	from future.hr.travel.policy import enabled

	return enabled() and bool(claim.exceptions_to_approve(doc))


def _final_approval(doc, decision: str):
	"""decide's final save of a request with its own level list: future.hr.travel.claim.final_approval
	(the travel claim's exceptions are approved with it, TR-19); nothing for any other."""
	if decision != "Approve" or doc.doctype != "Expense Claim" or not stored_levels(doc):
		return nullcontext()
	from future.hr.travel.claim import final_approval

	return final_approval(doc.doctype, doc.name)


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

	chain = doc_levels(full)
	level = min(max(level_of(full), 1), max(len(chain), 1))
	trail = _trail_with(full, level, user, decision, chain, reason)

	if decision == "Approve" and level < len(chain):
		_move_to_level(full, level + 1, chain, trail, reason)
		return

	with _deciding(doctype, name), _final_approval(full, decision):
		if kind is not None:
			kind.decide(frappe._dict(name=name), decision.lower(), reason)
		else:
			_decide_comp_off(full, decision, reason)
	frappe.db.set_value(doctype, name, TRAIL_FIELD, trail, update_modified=False)
	_inform_final(full, decision)


def _inform_final(doc, decision: str) -> None:
	"""Tell the holders of chain_inform_role (HR) of a final decision, for information only: one system
	notification each (no email). Never the applicant or the user who decided."""
	from future.mobile.connect.context import get_settings

	role = (get_settings().get(INFORM_ROLE_SETTING) or "").strip()
	if not role:
		return
	users = set(
		frappe.get_all(
			"Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent", distinct=True
		)
	)
	enabled = (
		set(frappe.get_all("User", filters={"name": ("in", list(users)), "enabled": 1}, pluck="name"))
		if users
		else set()
	)
	skip = {applicant_user(doc), frappe.session.user, "Administrator", "Guest"}
	recipients = sorted(enabled - skip)
	if not recipients:
		return
	who = doc.get("employee_name") or doc.get("employee") or ""
	subject = _(INFORMED_SUBJECT).format(
		_(doc.doctype), doc.name, who, _("approved") if decision == "Approve" else _("rejected")
	)
	for user in recipients:
		frappe.get_doc(
			{
				"doctype": "Notification Log",
				"for_user": user,
				"type": "Alert",
				"document_type": doc.doctype,
				"document_name": doc.name,
				"subject": subject,
				"from_user": frappe.session.user,
			}
		).insert(ignore_permissions=True)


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
LEVEL_SOURCE_FIELDS = LEVEL_FIELDS
# An open request, per doctype (as `_is_open`).
OPEN_FILTERS = {
	"Leave Application": {"docstatus": 0, "status": "Open"},
	"Expense Claim": {"docstatus": 0, "approval_status": "Draft"},
	"Attendance Request": {"docstatus": 0, ATTENDANCE_REJECTED_FIELD: 0},
	"Compensatory Leave Request": {"docstatus": 0, CLR_REJECTED_FIELD: 0},
	"Travel Request": {"docstatus": 0, CLR_REJECTED_FIELD: 0},
}
REPOINTED_COMMENT = "Re-routed to the employee's current approver for this level"
REPOINT_SAVEPOINT = "connect_chain_repoint"


def repoint_after_employee_change(doc, method=None):
	"""doc_events hook (Employee, on_update): when HR changes an employee's approval levels 1-4 or
	reports_to (HR-only fields: approvers.validate_employee_routing), each of the employee's open
	chain requests goes to whoever now holds its level (repoint_open_requests)."""
	if any(doc.has_value_changed(f) for f in LEVEL_SOURCE_FIELDS):
		repoint_open_requests(doc.name)


def repoint_open_requests(employee: str) -> dict[str, list[str]]:
	"""Re-point `employee`'s open chain requests to the chain as it is now, by who has decided
	(`_next_approver`), never by level number; the ported hr_api routing (level 0, the doctype's
	default approver) when the employee has no chain left. A request with its own level list keeps it
	(TR-17: never overwritten) and is re-pointed within it. The approver field, share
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
				doc = frappe.get_doc(doctype, name)
				moved = _repoint(doc, stored_levels(doc) or (chain if doctype not in STORED_ONLY else []))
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
			_(
				"These requests could not be moved to the employee's current approvers: {0}. "
				"See the Error Log."
			).format(", ".join(result["failed"])),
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
	chain = doc_levels(doc)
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
