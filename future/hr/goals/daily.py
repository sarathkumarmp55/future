"""Daily: refresh every open Admissions / Fee Revenue goal whose period includes yesterday (an open-ended
goal counts from its start date). One broken goal never stops the rest; the job runner commits."""

import frappe
from frappe.utils import add_days, cint, getdate, nowdate

from future.hr.goals import policy, sources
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
