"""What every request kind shares: the `Kind` interface the `requests` and `approvals` endpoints
dispatch to, and the pieces that are the same for every kind (frappe's permission and workflow
checks behind the decisions offered, the timeline, small formatters).

A kind adapts one HRMS doctype (Leave Application, Attendance Request, Shift Request) to the
app's common request shape. The endpoints own the common contract (who may call, the order of
the checks, the response keys every kind shares); a kind supplies its doctype's own fields and
rules."""

import json
from contextlib import contextmanager
from typing import ClassVar

import frappe
from frappe import _, _lt
from frappe.model.delete_doc import delete_dynamic_links
from frappe.model.naming import parse_naming_series
from frappe.model.workflow import apply_workflow, get_transitions, get_workflow_name
from frappe.utils import get_datetime, strip_html
from hrms.api import get_allowed_states_for_workflow

from future.mobile.utils.session import get_session_employee

# The decisions without a workflow, in the order the app shows them, with their button labels
# (translated when the detail is built).
DECISION_LABELS = {"approve": "Approve", "reject": "Reject"}
DECISIONS = tuple(DECISION_LABELS)
# The `status` a decision sets, for kinds with a status field.
DECISION_STATUSES = {"approve": "Approved", "reject": "Rejected"}
# What approvals.act answers when a kind refuses a self-decision. Lazy (`_lt`): class attributes
# are read at import time, before a language is set, and `_lt` keeps them visible to frappe's
# string extraction (approvals.act renders them with str()).
APPROVE_OWN_REQUEST = _lt("You cannot approve your own request.")
DECIDE_OWN_REQUEST = _lt("You cannot decide your own request.")
# Permission frappe checks for a workflow transition into a state of this docstatus.
WORKFLOW_PTYPES = {"0": "write", "1": "submit"}
# Comment types that describe what happened to a request (not shares, likes, attachments ...)
TIMELINE_COMMENT_TYPES = ("Comment", "Info", "Workflow")
STATUS_ACTIONS = {
	"Open": "Request reopened",
	"Approved": "Request approved",
	"Rejected": "Request rejected",
	"Cancelled": "Request cancelled",
}


class Kind:
	"""One request kind. Subclasses set the class attributes and implement the methods that raise
	NotImplementedError; the rest is shared.

	`doc` and `row` below are what `load` (or the kind's own get_all) returns: a frappe._dict of
	stored values, not a Document."""

	key: str  # "leave" | "attendance" | "shift"
	doctype: str
	system_comments: frozenset[str] = frozenset()  # hr_api's own comment texts, translated on read
	withdraw_removes: bool = False  # withdrawing deletes the request instead of cancelling it
	# What approvals.act answers when `self_decision_blocked` refuses the caller (str() translates).
	self_decision_message = APPROVE_OWN_REQUEST
	fields: tuple[str, ...] = ()  # what `load` reads: enough for detail, access and decisions
	summary_fields: tuple[str, ...] = ()  # what requests.mine reads for `summary`
	summary_order_by: str = "creation desc"
	# The permission frappe must grant the decider on a request outside a workflow (approvals.act
	# and action_details); most kinds are decided by submitting.
	decide_ptype: str = "submit"
	# The decisions without a workflow and their button labels (translated when the detail is built).
	decision_labels: dict = DECISION_LABELS
	# A kind's own decisions besides approve / reject, offered after them and applied by `decide`:
	# action -> (button label, what approvals.act answers when the reason is missing). Each needs a
	# reason (the text the approver types) and is never a rejection.
	extra_decisions: ClassVar[dict[str, tuple[str, str]]] = {}
	# False: the kind is not the employee's own request (requests.mine lists nothing of it).
	in_my_requests: bool = True
	# False: requests.get refuses the applicant (their own view of it is a Connect endpoint).
	employee_detail: bool = True
	# True: a kind newer than the released app builds; it shows (Approvals tabs, dashboard figures,
	# notification kind keys) only to a build that asks for it (kinds.offered).
	opt_in: bool = False

	# --- reading

	def workflow(self) -> str | None:
		"""The active Workflow on the doctype, if any (frappe caches the lookup)."""
		return get_workflow_name(self.doctype)

	def workflow_state_field(self) -> str | None:
		workflow = self.workflow()
		return workflow and frappe.get_cached_doc("Workflow", workflow).workflow_state_field

	def load(self, name: str, for_update: bool = False) -> frappe._dict | None:
		"""`fields` of one request, plus the workflow state field when a workflow is active and
		`modified` (approvals' stale-view check compares the value this read returns, so with
		for_update it is the latest committed one); None when there is no such request."""
		fields = self._with_state_field(self.fields)
		if "modified" not in fields:
			fields.append("modified")
		return frappe.db.get_value(self.doctype, name, fields, as_dict=True, for_update=for_update)

	def summary_query_fields(self) -> list[str]:
		"""What requests.mine reads: `summary_fields`, plus the workflow state field when a workflow
		is active (a kind's status may be its workflow state)."""
		return self._with_state_field(self.summary_fields)

	def _with_state_field(self, fields) -> list[str]:
		fields = list(fields)
		state_field = self.workflow_state_field()
		if state_field and state_field not in fields:
			fields.append(state_field)
		return fields

	def status(self, row) -> str:
		"""The D7 status (Open / Approved / Rejected / Cancelled) of a loaded request."""
		return row.status

	def status_filters(self, status: str) -> dict:
		"""get_all filters for the requests whose `status(row)` is `status` (a D7 value)."""
		return {"status": status}

	def status_or_filters(self, status: str) -> dict | None:
		"""get_all or_filters that go with `status_filters(status)`, when one of several conditions
		makes that status (None: the filters alone)."""
		return None

	def timeline_status(self, field: str, old, new) -> str | None:
		"""The D7 status a stored change (one Version `changed` entry: field, old, new) moved the
		request to, if any; the timeline shows it as an event. Kinds with a `status` field read it
		from there; a kind without one overrides this (see AttendanceKind)."""
		return new if field == "status" and new else None

	def prefetch_summaries(self, rows: list) -> None:
		"""Called by requests.mine with the whole page before `summary` runs on each row, so a kind
		that needs more than its own columns can read it for every row in one query (and keep it
		on the rows). Nothing by default."""

	def summary(self, row) -> dict:
		"""A requests.mine row: {name, kind, title, from_date, to_date, days, status, posting_date}."""
		raise NotImplementedError

	def detail(self, doc, is_own: bool) -> dict:
		"""The requests.get body (the caller has already checked access); `is_own`: the caller is
		the applicant."""
		raise NotImplementedError

	# --- deciding

	def is_open(self, doc) -> bool:
		"""Still waiting for a decision: the only state in which anything is offered or accepted."""
		raise NotImplementedError

	def can_decide(self, user: str, doc, cache: dict | None = None) -> bool:
		"""hr_api's identity check: `user` may open and decide this request. `cache`, when given, is
		shared by the caller across calls (one queue listing)."""
		raise NotImplementedError

	def has_queue(self, user: str) -> bool:
		"""D9: the user gets this kind's Approvals segment (and its count), even when it is empty."""
		raise NotImplementedError

	def queue(self, user: str) -> list:
		"""Open requests waiting for `user`, newest first, already filtered by `can_decide`."""
		raise NotImplementedError

	def workflow_queue_filters(self, user: str, open_status: str | None = None, exclude=()) -> dict | None:
		"""What a queue adds for an active workflow: the requests in a state `user` has a transition
		from (HRMS's get_allowed_states_for_workflow), less the states in `exclude`. {} without a
		workflow; None when no such state is left (the queue is empty, no query needed).

		Where the state field is `status` itself, the queue's own `status` filter already pins the
		open state (`open_status`): the user needs a transition from it, and adds no filter."""
		workflow = self.workflow()
		if not workflow:
			return {}
		wf = frappe.get_cached_doc("Workflow", workflow)
		states = [s for s in get_allowed_states_for_workflow(wf, user) if s not in exclude]
		if wf.workflow_state_field == "status":
			return {} if open_status in states else None
		return {wf.workflow_state_field: ("in", states)} if states else None

	def count(self, user: str) -> int:
		"""len(queue(user)); a kind may answer it more cheaply."""
		return len(self.queue(user))

	def queue_row(self, row) -> dict:
		"""An approvals.list row for one row of `queue`."""
		raise NotImplementedError

	def context(self, doc) -> dict:
		"""What approvals.get adds for the approver, besides the detail and the actions."""
		return {}

	def not_decidable_reason(self, doc) -> str | None:
		"""Why this request is never decided in the app (a translated sentence), whoever looks at it;
		None (the default) when it may be. approvals.get then offers no actions."""
		return None

	def check_app_decision(self, doc) -> None:
		"""Refuse (a plain sentence) a decision the app may not take on this request at any level of its
		approval, before anything is written. Nothing by default (ExpenseKind: travel claims)."""

	def self_decision_blocked(self, doc, decision: str) -> bool:
		"""The caller may not take `decision` ("approve" or "reject") on this request because it
		is their own."""
		raise NotImplementedError

	def is_rejection(self, workflow: str, transition) -> bool:
		"""Applying this workflow transition rejects the request (approvals.act then requires a
		reason, and the button is marked as a rejection). By default: the state field is `status`
		and the next state is "Rejected", or the next state sets `status` to "Rejected". A kind
		without a `status` field overrides this."""
		return is_rejection(workflow, transition)

	def decide(self, doc, decision: str, reason: str) -> None:
		"""Apply "approve" or "reject" where no workflow is active. approvals.act has already run
		every check (identity, open, frappe's submit permission, self-decision, reason)."""
		raise NotImplementedError

	def apply_workflow_action(self, doc, action: str, rejection: bool, reason: str = "") -> None:
		"""Apply a workflow action to `doc` (a Document) where a workflow is active, and store the
		reason (add_reason); approvals.act has run every check. frappe's workflow engine by default;
		a kind adds what its decisions need."""
		apply_workflow_or_reload(doc, action)
		add_reason(doc, rejection, reason)

	def action_details(self, doc) -> list[dict]:
		"""The decisions approvals.act would accept from the session user, frappe's own permission
		checks included (role permissions, User Permissions, shares), so the app never offers a
		button frappe would refuse: [{"action": <what act takes>, "label": _(action),
		"is_rejection": bool}]. With a workflow the actions are its transitions."""
		if not self.is_open(doc):
			return []
		workflow = self.workflow()
		if workflow:
			if not frappe_allows(self.doctype, doc.name, "read"):  # get_transitions would raise
				return []
			blocked = self._blocked_decisions(doc)
			full = frappe.get_doc(self.doctype, doc.name)
			details = []
			for t in get_transitions(full):
				rejection = self.is_rejection(workflow, t)
				if not blocked["reject" if rejection else "approve"] and transition_allowed(
					workflow, full, t
				):
					details.append({"action": t.action, "label": _(t.action), "is_rejection": rejection})
			return details
		if not frappe_allows(self.doctype, doc.name, self.decide_ptype):
			return []
		blocked = self._blocked_decisions(doc)
		return [
			{"action": d, "label": _(self.decision_labels[d]), "is_rejection": d == "reject"}
			for d in DECISIONS
			if not blocked[d]
		] + [
			{"action": d, "label": _(label), "is_rejection": False}
			for d, (label, _missing) in self.extra_decisions.items()
			if not blocked["approve"]
		]

	def _blocked_decisions(self, doc) -> dict[str, bool]:
		"""self_decision_blocked for each decision, asked once per call however many workflow
		transitions there are (it reads the session employee and settings)."""
		return {d: self.self_decision_blocked(doc, d) for d in DECISIONS}

	# --- withdrawing

	def can_withdraw(self, doc, is_own: bool) -> bool:
		"""Exactly what `withdraw` accepts from the caller."""
		raise NotImplementedError

	def withdraw(self, name: str, employee: str) -> dict:
		"""Withdraw `employee`'s own request: {"name", "status", "removed"}."""
		raise NotImplementedError


class WithdrawDeletesDraft:
	"""Withdrawing by deleting (PD7), for kinds whose drafts an employee may delete (Expense Claim,
	Employee Advance): the session employee's own open draft (`is_open`), and only when the user's
	own role permissions include delete (stock Employee has none; a site's "Employee Self Service"
	role may). frappe.delete_doc removes what is attached (receipts) and remove_request_references
	what points at it. Mixed in before Kind."""

	withdraw_removes = True
	withdraw_fields: tuple[str, ...] = ("employee", "docstatus")  # what is_open reads, and employee

	def can_withdraw(self, doc, is_own: bool) -> bool:
		"""Exactly what `withdraw` accepts."""
		return (
			is_own
			and self.is_open(doc)
			and doc.employee == get_session_employee(required=False)
			and bool(frappe.has_permission(self.doctype, "delete", doc=doc.name))
		)

	def withdraw(self, name: str, employee: str) -> dict:
		"""Delete `employee`'s own open draft with the caller's own permissions."""
		row = frappe.db.get_value(
			self.doctype, name, list(self.withdraw_fields), as_dict=True, for_update=True
		)
		if not row or row.employee != employee:
			frappe.throw(_("You can only withdraw your own requests."), frappe.PermissionError)
		if not self.is_open(row):
			frappe.throw(_("Only open requests can be withdrawn."))
		if not frappe.has_permission(self.doctype, "delete", doc=name):
			frappe.throw(_("Not permitted"), frappe.PermissionError)
		frappe.delete_doc(self.doctype, name)
		return {"name": name, "status": "Cancelled", "removed": True}


def add_reason(doc, rejection: bool, reason: str) -> None:
	"""The approver's reason on the request's timeline, stored the same way on every decision path
	(with or without a workflow): a rejection's as a Comment, an approval's as Info, as Plan 2 stores
	leave decisions."""
	if reason:
		doc.add_comment("Comment" if rejection else "Info", reason)


def apply_workflow_or_reload(doc, action: str) -> bool:
	"""frappe's apply_workflow on `doc`. True when the transition is applied now; False when frappe
	queued the submit instead (the doctype submits in the background, `queue_in_background`), in
	which case apply_workflow returns None and `doc` is reloaded: nothing was decided yet, and the
	caller tells nobody."""
	if apply_workflow(doc, action) is None:
		doc.reload()
		return False
	return True


@contextmanager
def atomic_decision(doc, savepoint: str):
	"""A decision on `doc` (a Document of a doctype with HRMS's PWANotificationsMixin: Leave
	Application, Shift Request) that holds as a whole or leaves nothing behind (D14). HRMS may refuse
	its submit (shift: the Shift Assignment it creates overlaps another; leave: the balance was
	already carried forward, attendance cannot be updated); then the status save, its Version,
	comments, what the submit created and the workflow state roll back to a savepoint, and HRMS's
	message is what the caller gets.

	HRMS tells the employee from on_update as soon as `status` changes (on a workflow submit too),
	i.e. before the submit that may fail, and a PWA Notification pushes as it is inserted, which no
	rollback undoes. So HRMS's own notify_approval_status is held back on `doc` for the decision,
	and run once it has held: against the request as it was before, so HRMS sends its message only
	when the decision changed `status` to Approved or Rejected. Realtime refetch events the undone
	saves queued for after commit are dropped with them.

	Yields a frappe._dict; the caller sets `notify` False when nothing was decided after all (a
	workflow submit frappe queued in the background)."""
	before = frappe.get_doc(doc.as_dict())  # the request as it is before the decision
	outcome = frappe._dict(notify=True)
	doc.notify_approval_status = _held_back
	realtime = len(getattr(frappe.local, "_realtime_log", ()))
	frappe.db.savepoint(savepoint)
	try:
		yield outcome
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		raise  # MariaDB has rolled back (or still holds) more than the savepoint
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		del getattr(frappe.local, "_realtime_log", [])[realtime:]
		raise
	finally:
		del doc.notify_approval_status
	if outcome.notify:
		doc._doc_before_save = before  # HRMS compares `status` with this
		doc.notify_approval_status()


def _held_back() -> None:
	"""Stands in for HRMS's notify_approval_status during a decision (atomic_decision)."""


# --- frappe's permission and workflow checks


def frappe_allows(doctype: str, name: str, ptype: str) -> bool:
	"""frappe's own check for the session user (role permissions, User Permissions, shares)."""
	return bool(frappe.has_permission(doctype, ptype, doc=name))


def next_state(workflow: str, transition):
	"""The Workflow Document State row `transition` leads to (None if the workflow lacks it)."""
	wf = frappe.get_cached_doc("Workflow", workflow)
	return next((s for s in wf.states if s.state == transition.next_state), None)


def transition_allowed(workflow: str, doc, transition) -> bool:
	"""Whether frappe would let the session user apply `transition`: apply_workflow saves (write)
	into a draft state and submits (submit) into a submitted one."""
	state = next_state(workflow, transition)
	ptype = WORKFLOW_PTYPES.get(str(state.doc_status or 0)) if state else None
	return bool(ptype) and frappe_allows(doc.doctype, doc.name, ptype)


def is_rejection(workflow: str, transition) -> bool:
	"""Kind.is_rejection's default, for kinds with a `status` field."""
	if frappe.get_cached_doc("Workflow", workflow).workflow_state_field == "status":
		return transition.next_state == "Rejected"
	state = next_state(workflow, transition)
	return bool(state and state.update_field == "status" and state.update_value == "Rejected")


def is_applicant(doc) -> bool:
	"""The caller is the applicant: the session employee, or the applicant Employee's user."""
	return doc.employee == get_session_employee(required=False) or frappe.session.user == frappe.db.get_value(
		"Employee", doc.employee, "user_id"
	)


# --- timeline and formatting


def timeline(kind: Kind, doc) -> list[dict]:
	"""Creation, status changes and comments of this one request, oldest first.

	Status changes come from Version rows, which frappe writes in the same transaction as every
	save, submit and cancel on any path (desk, REST, workflow, hr_api) while the doctype tracks
	changes (hr_api keeps track_changes on, see custom_fields.DOCTYPE_PROPERTIES), with who and
	when. `kind.timeline_status` turns each change into a status: the `status` field by default,
	docstatus for a kind without one.

	Only system texts are translated (the kind's own comments and workflow state names); what a
	person typed is shown as written. `by` is always a full name, never an email address."""
	events = [(get_datetime(doc.creation), doc.owner, _("Request created"))]

	for v in frappe.get_all(
		"Version",
		filters={"ref_doctype": kind.doctype, "docname": doc.name},
		fields=["owner", "creation", "data"],
		order_by="creation asc",
	):
		try:
			changed = json.loads(v.data or "{}").get("changed") or []
		except ValueError:
			continue
		for field, old, new in (c for c in changed if len(c) == 3):
			status = kind.timeline_status(field, old, new)
			if status:
				events.append((get_datetime(v.creation), v.owner, _status_action(status)))

	for c in frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": kind.doctype,
			"reference_name": doc.name,
			"comment_type": ("in", TIMELINE_COMMENT_TYPES),
		},
		fields=["owner", "comment_type", "comment_email", "creation", "content"],
		order_by="creation asc",
	):
		text = strip_html(c.content or "").strip()
		if not text:
			continue
		if c.comment_type == "Workflow" or (c.comment_type == "Info" and text in kind.system_comments):
			text = _(text)
		events.append((get_datetime(c.creation), c.comment_email or c.owner, text))

	events.sort(key=lambda e: e[0])  # stable: same-instant events keep the order above
	return [
		{"action": action, "by": author(by), "at": at.strftime("%Y-%m-%d %H:%M:%S")}
		for at, by, action in events
	]


def _status_action(status: str) -> str:
	if status in STATUS_ACTIONS:
		return _(STATUS_ACTIONS[status])
	return _("Status changed to {0}").format(status)


def author(user: str | None) -> str:
	"""The User's full name; "Unknown" when there is no such User (never echo the raw address)."""
	row = user and frappe.db.get_value("User", user, ["full_name", "first_name"], as_dict=True)
	return (row and (row.full_name or row.first_name)) or _("Unknown")


def user_ref(user: str | None) -> dict | None:
	"""{user, full_name}, or None when there is no user."""
	if not user:
		return None
	return {"user": user, "full_name": author(user)}


def date_str(value) -> str | None:
	return str(value) if value else None


# --- deleted requests


def remove_request_references(doc, method=None):
	"""doc_events hook (after_delete) for request doctypes an employee may delete (Attendance
	Request, D3): nothing may keep pointing at the deleted request, or the app's lists would offer
	something that no longer opens.

	- PWA Notifications (HRMS's, which the app lists and counts as unread) reference it by name;
	  frappe knows nothing about them, so they are deleted here.
	- Comments, Versions, shares, Notification Logs, ToDos and the like: frappe's own
	  delete_dynamic_links removes them, but only from a background job after commit. It runs
	  here too, in the same transaction, so the app never sees them in between (or for good,
	  when no worker is running); the job then finds nothing left to do.
	- The name is never given out again (keep_series_past)."""
	keep_series_past(doc)
	frappe.db.delete(
		"PWA Notification",
		{"reference_document_type": doc.doctype, "reference_document_name": doc.name},
	)
	delete_dynamic_links(doc.doctype, doc.name)


def keep_series_past(doc) -> None:
	"""frappe.delete_doc rolls the name series back when the deleted document was the last of it
	(naming.revert_series_if_last; delete_doc has no flag to skip that). The next request would
	then get this name again, and the delete_dynamic_links job frappe queued for the deleted one
	would, if it ran late, delete the new request's comments, versions and shares. So the counter
	goes back up to at least this document's number. after_delete runs after the revert; the
	prefix and number are read from the name as frappe reads them (the resolved prefix length does
	not depend on the date), for a naming series without hashes too (frappe appends them)."""
	autoname = doc.meta.autoname or ""
	by_series = autoname.startswith("naming_series:")
	key = doc.get("naming_series") if by_series else autoname
	if not key:
		return
	if ".#" in key:
		prefix, hashes = key.rsplit(".", 1)
		if not hashes or set(hashes) != {"#"}:
			return
	elif by_series:
		prefix = key  # a series without hashes gets ".#####" (HR-EXP-.YYYY.-: set_name_by_naming_series)
	else:
		return
	boundary = len(parse_naming_series(prefix.split("."), doc=doc))
	number = doc.name[boundary:]
	if not number.isdigit():
		return
	frappe.db.sql(
		"update `tabSeries` set `current` = greatest(`current`, %s) where `name` = %s",
		(int(number), doc.name[:boundary]),
	)
