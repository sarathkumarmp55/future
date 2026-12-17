"""Goals on HRMS Goal: assignments (one goal per person), progress updates and closure.

Every goal belongs to one person with their own target (no HRMS goal tree). A Manual goal's achieved
value is its latest Goal Update row; Admissions / Fee Revenue goals are filled from ERP (Task 4). An
assigned or targeted goal ("ours") gets progress = min(achieved / target x 100, 100), and HRMS's
automatic "Completed" at 100% is held at "In Progress" until an HOD or HR closes it with remarks.
"""

import frappe
from frappe import _
from frappe.utils import flt, today

from future.hr.goals import policy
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
	doc.save(ignore_permissions=True)


def close(goal: str, remarks: str, final_value: float | None = None) -> None:
	"""Close a goal (status Completed) with remarks; an HOD over the employee or HR. A final value is
	recorded as a last update row and becomes the achieved value."""
	require_enabled(FEATURE)
	doc = frappe.get_doc("Goal", goal)
	user = frappe.session.user
	if not policy.can_close(user, doc.employee):
		frappe.throw(_("Only the HOD or HR can close this goal."), frappe.PermissionError)
	remarks = (remarks or "").strip()
	if not remarks:
		frappe.throw(_("Closure remarks are required."))
	if doc.status in policy.CLOSED:
		frappe.throw(_("This goal is already closed."))
	if final_value is not None:
		value = flt(final_value)
		if value < 0:
			frappe.throw(_("The value cannot be negative."))
		doc.append(
			"custom_updates",
			{"date": today(), "value": value, "note": _("Final figure at closure"), "by": user},
		)
		doc.custom_achieved_value = value
	doc.custom_closure_remarks = remarks
	doc.status = COMPLETED
	doc.flags.closing = True
	doc.save(ignore_permissions=True)


# Goal validate (doc_events, after HRMS's own validate and set_status)


def on_goal_validate(doc, method=None) -> None:
	for row in doc.get("custom_updates") or []:
		row.by = row.by or frappe.session.user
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


def _ours(doc) -> bool:
	"""A goal from an assignment or with a target; other HRMS goals keep HRMS's own behaviour."""
	return bool(doc.custom_assignment) or flt(doc.custom_target_value) > 0


def _hold_status(doc) -> None:
	"""HRMS's set_status (run before this, from the progress as it was) marks Completed at 100% and
	reopens below it; ours are Completed exactly when closed with remarks, else Pending / In Progress
	from the progress. Archived (and HRMS's Closed) are left alone."""
	if doc.status in ("Archived", "Closed"):
		return
	if doc.flags.closing or doc.custom_closure_remarks:
		doc.status = COMPLETED
	else:
		doc.status = "Pending" if flt(doc.progress) == 0 else "In Progress"
