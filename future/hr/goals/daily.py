"""Daily: refresh every open Admissions / Fee Revenue goal whose period includes yesterday (an open-ended
goal counts from its start date). One broken goal never stops the rest; the job runner commits."""

import frappe
from frappe.utils import add_days, cint, getdate, nowdate

from future.hr.goals import notify, policy, sources
from future.hr.performance.policy import settings

SAVEPOINT = "goals_daily"


def run(today=None) -> dict:
	"""Returns {"refreshed": n} (goals whose figure changed). Does nothing while Goals is switched off."""
	counts = {"refreshed": 0}
	if not cint(settings().get("goals_enabled")):
		return counts
	day = add_days(getdate(today or nowdate()), -1)
	names = frappe.get_all(
		"Goal",
		filters={
			"custom_source": ("in", sources.AUTO),
			"status": ("not in", policy.CLOSED),
			"start_date": ("<=", day),
		},
		or_filters=[["end_date", ">=", day], ["end_date", "is", "not set"]],
		pluck="name",
	)
	previous = frappe.session.user
	frappe.set_user("Administrator")
	try:
		for name in names:
			_guarded(counts, name)
	finally:
		frappe.set_user(previous)
	return counts


def _guarded(counts: dict, name: str) -> None:
	frappe.db.savepoint(SAVEPOINT)
	try:
		doc = frappe.get_doc("Goal", name)
		before = doc.custom_achieved_value
		sources.update_goal(doc)
		if doc.custom_achieved_value != before:
			counts["refreshed"] += 1
	except Exception:  # noqa: BLE001 - logged below, the loop goes on
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.log_error(
			title=f"Goals: refresh failed for {name}", reference_doctype="Goal", reference_name=name
		)


def remind(today=None) -> dict:
	"""On the settings' reminder day of the month, the owner and HODs of every open Manual goal in
	period with no update this month are reminded, once per goal and month. {"reminded": n} goals."""
	counts = {"reminded": 0}
	conf = settings()
	day_of_month = cint(conf.get("goal_update_reminder_day"))
	if not cint(conf.get("goals_enabled")) or not day_of_month:
		return counts
	day = getdate(today or nowdate())
	if day.day != day_of_month:
		return counts
	month = day.strftime("%Y-%m")
	first = day.replace(day=1)
	goals = frappe.get_all(
		"Goal",
		filters={"status": ("not in", policy.CLOSED), "is_group": 0, "start_date": ("<=", day)},
		or_filters=[["end_date", ">=", day], ["end_date", "is", "not set"]],
		fields=["name", "employee", "custom_source"],
	)
	goals = [g for g in goals if (g.custom_source or policy.MANUAL) == policy.MANUAL]
	if not goals:
		return counts
	updated = set(
		frappe.get_all(
			"Goal Update",
			filters={
				"parenttype": "Goal",
				"parent": ("in", [g.name for g in goals]),
				"date": (">=", first),
				"parentfield": "custom_updates",
			},
			pluck="parent",
		)
	)
	previous = frappe.session.user
	frappe.set_user("Administrator")
	try:
		for goal in goals:
			if goal.name not in updated and _remind_one(goal, month):
				counts["reminded"] += 1
	finally:
		frappe.set_user(previous)
	return counts


def _remind_one(goal, month: str) -> bool:
	frappe.db.savepoint(SAVEPOINT)
	try:
		employees = [goal.employee, *policy.hods_of(goal.employee)]
		users = [frappe.db.get_value("Employee", e, "user_id") for e in employees]
		return bool(notify.update_due(frappe.get_doc("Goal", goal.name), month, users))
	except Exception:  # noqa: BLE001 - logged below, the loop goes on
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.log_error(
			title=f"Goals: reminder failed for {goal.name}",
			reference_doctype="Goal",
			reference_name=goal.name,
		)
		return False
