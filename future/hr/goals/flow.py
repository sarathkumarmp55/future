"""Goals on HRMS Goal: assignments (one goal per person), progress updates and closure.

Every goal belongs to one person with their own target (no HRMS goal tree). A Manual goal's achieved
value is its latest Goal Update row; Admissions / Fee Revenue goals are filled from ERP (Task 4). An
assigned or targeted goal ("ours") gets progress = min(achieved / target x 100, 100), and HRMS's
automatic "Completed" at 100% is held at "In Progress" until an HOD or HR closes it with remarks.
"""

import frappe
from frappe import _
from frappe.utils import cstr, flt, get_datetime, getdate, now_datetime, today

from future.hr.goals import notify, policy, scoring
from future.hr.performance.policy import require_enabled

ASSIGNMENT = "Goal Assignment"
FEATURE = "goals"
COMPLETED = "Completed"
# what an assignment keeps in step on its open goals
SYNCED = {
	"custom_target_value": "target_value",
	"start_date": "start_date",
	"end_date": "end_date",
	"custom_unit": "unit",
	"custom_measurement": "measurement",
	"custom_weight": "weight",
}


# assignments


def apply_assignment(name: str) -> list[str]:
	"""One Goal per person in scope (skipping those who already have one from this assignment), and
	the assignment's target, dates, unit and measurement on its open goals. The new goals' names."""
	require_enabled(FEATURE)
	doc = frappe.get_doc(ASSIGNMENT, name)
	_require_manage(doc)
	created = _create_missing(doc)
	_sync_open_goals(doc)
	return created


def add_new_members(name: str) -> list[str]:
	"""Goals for people who came into the assignment's scope after it was made."""
	require_enabled(FEATURE)
	doc = frappe.get_doc(ASSIGNMENT, name)
	_require_manage(doc)
	return _create_missing(doc)


def on_assignment_update(doc) -> None:
	"""Goal Assignment on_update: a new assignment creates its goals; a later save only updates the open
	goals (people who joined the scope since are added by add_new_members)."""
	if doc.flags.in_insert:
		_create_missing(doc)
	else:
		_sync_open_goals(doc)


def _require_manage(doc) -> None:
	if not policy.can_manage(frappe.session.user, doc):
		frappe.throw(_("You cannot manage this goal assignment."), frappe.PermissionError)


def _create_missing(doc) -> list[str]:
	existing = set(frappe.get_all("Goal", filters={"custom_assignment": doc.name}, pluck="employee"))
	created = []
	for employee in policy.members(doc):
		if employee in existing:
			continue
		goal = frappe.get_doc(
			{
				"doctype": "Goal",
				"goal_name": doc.goal_name,
				"employee": employee,
				"custom_source": doc.source,
				"custom_assignment": doc.name,
				"custom_assigned_by": doc.created_by_user,
				**{field: doc.get(source) for field, source in SYNCED.items()},
			}
		)
		goal.flags.via_goals_flow = True
		goal.insert(ignore_permissions=True)
		created.append(goal.name)
	return created


def _sync_open_goals(doc) -> None:
	names = frappe.get_all(
		"Goal", filters={"custom_assignment": doc.name, "status": ("not in", policy.CLOSED)}, pluck="name"
	)
	for name in names:
		goal = frappe.get_doc("Goal", name)
		changed = False
		for field, source in SYNCED.items():
			if goal.get(field) != doc.get(source):
				goal.set(field, doc.get(source))
				changed = True
		if changed:
			goal.flags.via_goals_flow = True
			goal.save(ignore_permissions=True)


# updates and closure


def add_update(goal: str, value: float, note: str) -> None:
	"""A progress update on a Manual goal by the employee, their RM or an HOD over them: a Goal Update
	row (today, value, note, by) and achieved = value, counting at once."""
	require_enabled(FEATURE)
	doc = frappe.get_doc("Goal", goal)
	user = frappe.session.user
	if not policy.can_update(user, doc.employee):
		frappe.throw(_("You cannot update this goal."), frappe.PermissionError)
	if (doc.custom_source or policy.MANUAL) != policy.MANUAL:
		frappe.throw(_("This goal is calculated automatically from {0}.").format(_(doc.custom_source)))
	if doc.status in policy.CLOSED:
		frappe.throw(_("This goal is closed."))
	value = flt(value)
	if value < 0:
		frappe.throw(_("The value cannot be negative."))
	doc.append("custom_updates", {"date": today(), "value": value, "note": note, "by": user})
	doc.custom_achieved_value = value
	doc.flags.via_goals_flow = True
	doc.save(ignore_permissions=True)


NEXT_STEP_MISSING = (
	"Please give the next step. If you are on an older app, please update the app to close goals."
)


def close(goal: str, remarks: str, final_value: float | None = None, next_step: str | None = None) -> None:
	"""Close a goal (status Completed); an HOD over the employee or HR. A final value is recorded as a
	last update row and becomes the achieved value. The result is set here: Achieved when the achieved
	value reaches the target, else Not Achieved, which needs remarks and a next step."""
	require_enabled(FEATURE)
	doc = frappe.get_doc("Goal", goal)
	user = frappe.session.user
	if not policy.can_close(user, doc.employee):
		frappe.throw(_("Only the HOD or HR can close this goal."), frappe.PermissionError)
	remarks = (remarks or "").strip()
	next_step = (next_step or "").strip()
	if doc.status in policy.CLOSED:
		frappe.throw(_("This goal is already closed."))
	value = None
	if final_value is not None:
		value = flt(final_value)
		if value < 0:
			frappe.throw(_("The value cannot be negative."))
	result = scoring.result_for(
		doc.custom_achieved_value if value is None else value, doc.custom_target_value
	)
	if result == "Not Achieved":
		if not remarks:
			frappe.throw(_("Closure remarks are required."))
		if not next_step:
			frappe.throw(_(NEXT_STEP_MISSING))
	if value is not None:
		doc.append(
			"custom_updates",
			{"date": today(), "value": value, "note": _("Final figure at closure"), "by": user},
		)
		doc.custom_achieved_value = value
	doc.custom_closure_remarks = remarks
	doc.custom_result = result
	doc.custom_next_step = next_step if result == "Not Achieved" else ""
	doc.status = COMPLETED
	doc.flags.closing = True
	doc.flags.via_goals_flow = True
	doc.save(ignore_permissions=True)


def ask(goal: str, question: str) -> None:
	"""Ask details on an open goal: the setter, HR or management add a question; the owner is notified."""
	require_enabled(FEATURE)
	doc = frappe.get_doc("Goal", goal)
	user = frappe.session.user
	if doc.status in policy.CLOSED:
		frappe.throw(_("This goal is closed."))
	if not policy.can_ask(user, doc):
		frappe.throw(_("You cannot ask about this goal."), frappe.PermissionError)
	question = (question or "").strip()
	if not question:
		frappe.throw(_("Please write the question."))
	doc.append("custom_queries", {"question": question, "asked_by": user, "asked_on": now_datetime()})
	doc.flags.via_goals_flow = True
	doc.save(ignore_permissions=True)
	notify.asked(doc)


def answer(goal: str, answer: str) -> None:
	"""Answer the latest unanswered question: the owner or an HOD over them; the asker is notified."""
	require_enabled(FEATURE)
	doc = frappe.get_doc("Goal", goal)
	user = frappe.session.user
	if doc.status in policy.CLOSED:
		frappe.throw(_("This goal is closed."))
	if not policy.can_answer_role(user, doc):
		frappe.throw(_("You cannot answer on this goal."), frappe.PermissionError)
	answer = (answer or "").strip()
	if not answer:
		frappe.throw(_("Please write the answer."))
	row = policy.open_query(doc)
	if not row:
		frappe.throw(_("There is no open question on this goal."))
	row.answer = answer
	row.answered_by = user
	row.answered_on = now_datetime()
	doc.flags.via_goals_flow = True
	doc.save(ignore_permissions=True)
	notify.answered(doc, row.asked_by)


# Goal validate (doc_events, after HRMS's own validate and set_status)


def on_goal_validate(doc, method=None) -> None:
	before = doc.get_doc_before_save()
	_guard_flow_fields(doc, before)
	known = {row.name for row in before.get("custom_updates") or []} if before else set()
	for row in doc.get("custom_updates") or []:
		if not row.name or row.name not in known:
			row.by = frappe.session.user  # a new row is always by whoever enters it
		row.date = row.date or today()
	if not _ours(doc):
		return
	if (doc.custom_source or policy.MANUAL) == policy.MANUAL and doc.get("custom_updates"):
		doc.custom_achieved_value = flt(doc.custom_updates[-1].value)
	target = flt(doc.custom_target_value)
	if target > 0:
		progress = min(flt(doc.custom_achieved_value) / target * 100, 100)
		doc.progress = flt(max(progress, 0), doc.precision("progress"))
	_hold_status(doc)


# set only by the goals flow (add_update, close, assignments); custom_achieved_value is not among them:
# auto sources (Task 4) write it directly, and a Manual goal's value comes from its update rows anyway
FLOW_FIELDS = (
	"custom_assignment",
	"custom_assigned_by",
	"custom_closure_remarks",
	"custom_result",
	"custom_next_step",
)


def _privileged(user: str) -> bool:
	return policy.base.is_hr(user) or "System Manager" in frappe.get_roles(user)


def _rows(doc) -> list[tuple]:
	"""The update rows, normalised (a client sends dates and numbers as strings)."""
	return [
		(row.name, str(getdate(row.date)) if row.date else "", flt(row.value), cstr(row.note), cstr(row.by))
		for row in doc.get("custom_updates") or []
	]


def _queries(doc) -> list[tuple]:
	return [
		(
			row.name,
			cstr(row.question),
			cstr(row.asked_by),
			str(get_datetime(row.asked_on)) if row.asked_on else "",
			cstr(row.answer),
			cstr(row.answered_by),
			str(get_datetime(row.answered_on)) if row.answered_on else "",
		)
		for row in doc.get("custom_queries") or []
	]


def _guard_flow_fields(doc, before) -> None:
	"""Outside the flow, only HR / System Managers may set the assignment, assigned-by, closure remarks, the result,
	next step, queries or the update rows: role rights let an employee create and write goals over /api/resource, and the
	read-only flags are only for the form."""
	user = frappe.session.user
	if doc.flags.via_goals_flow or _privileged(user):
		return
	# the weight counts in the employee's score: a setter's (ruling GM-5), else the flow's
	if flt(doc.get("custom_weight")) != flt(before.get("custom_weight") if before else 0) and not (
		policy.is_setter(user)
	):
		frappe.throw(
			_("{0} can only be changed by whoever sets goals.").format(
				_(doc.meta.get_label("custom_weight"))
			),
			frappe.PermissionError,
		)
	if before is None:
		changed = (
			[f for f in FLOW_FIELDS if doc.get(f)]
			+ (["custom_updates"] if doc.get("custom_updates") else [])
			+ (["custom_queries"] if doc.get("custom_queries") else [])
		)
	else:
		changed = [f for f in FLOW_FIELDS if (doc.get(f) or None) != (before.get(f) or None)]
		if _rows(doc) != _rows(before):
			changed.append("custom_updates")
		if _queries(doc) != _queries(before):
			changed.append("custom_queries")
	if changed:
		labels = ", ".join(_(doc.meta.get_label(f)) for f in changed)
		frappe.throw(
			_("{0} can only be changed through goal assignments, progress updates and closure.").format(
				labels
			),
			frappe.PermissionError,
		)


def _ours(doc) -> bool:
	"""A goal from an assignment or with a target; other HRMS goals keep HRMS's own behaviour."""
	return bool(doc.custom_assignment) or flt(doc.custom_target_value) > 0


def _hold_status(doc) -> None:
	"""HRMS's set_status (run before this, from the progress as it was) marks Completed at 100% and
	reopens below it; ours are Completed exactly when closed with remarks, else Pending / In Progress
	from the progress. Archived (and HRMS's Closed) are left alone."""
	if doc.status in ("Archived", "Closed"):
		return
	if doc.flags.closing or doc.custom_closure_remarks or doc.custom_result:
		doc.status = COMPLETED
	else:
		doc.status = "Pending" if flt(doc.progress) == 0 else "In Progress"
