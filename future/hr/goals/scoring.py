"""Goal scoring: achievement, RAG colour, overall score, close result and quarter bounds. Pure helpers."""

import datetime

import frappe
from frappe.utils import flt, getdate, nowdate

# a goal in one of these statuses is closed (HRMS uses "Closed" too); policy.CLOSED is this tuple
CLOSED = ("Completed", "Archived", "Closed")


def amber_gap() -> int:
	from future.hr.performance.policy import settings

	value = settings().get("goal_amber_gap")
	return int(value) if value not in (None, "") else 20


def achievement(goal) -> float:
	"""min(achieved / target * 100, 100); 0 when there is no target."""
	target = flt(goal.get("custom_target_value"))
	if target <= 0:
		return 0.0
	return round(min(flt(goal.get("custom_achieved_value")) / target * 100, 100), 2)


def rag(goal, today=None, amber=None) -> str:
	"""Green / Amber / Red. amber: the amber gap, passed by loops so the settings are read once.
	future/public/js/goal_list.js mirrors this rule: change both together."""
	if goal.get("status") in CLOSED or goal.get("custom_result"):
		return "Red" if goal.get("custom_result") == "Not Achieved" else "Green"
	start, end = goal.get("start_date"), goal.get("end_date")
	if not end or flt(goal.get("custom_target_value")) <= 0:
		return "Green"
	today = getdate(today or nowdate())
	end = getdate(end)
	if today > end:
		return "Red"
	if not start:
		return "Green"
	start = getdate(start)
	days = (end - start).days + 1
	if days <= 0:
		return "Green"
	expected = min(max((today - start).days / days * 100, 0), 100)
	gap = expected - flt(goal.get("progress"))
	if gap <= 0:
		return "Green"
	return "Amber" if gap <= (amber_gap() if amber is None else amber) else "Red"


def score(goals) -> dict:
	"""Weighted score over goals with a weight; plain average when none has a weight."""
	goals = list(goals)
	if not goals:
		return {"score": None, "weight_total": 0.0, "count": 0}
	weighted = [g for g in goals if flt(g.get("custom_weight")) > 0]
	weight_total = sum(flt(g.get("custom_weight")) for g in weighted)
	if weighted:
		value = sum(flt(g.get("custom_weight")) * achievement(g) for g in weighted) / weight_total
	else:
		value = sum(achievement(g) for g in goals) / len(goals)
	return {"score": round(value, 2), "weight_total": weight_total, "count": len(goals)}


def result_for(achieved: float, target: float) -> str:
	return "Achieved" if flt(achieved) >= flt(target) else "Not Achieved"


def quarter_bounds(day) -> tuple[datetime.date, datetime.date]:
	day = getdate(day)
	first_month = (day.month - 1) // 3 * 3 + 1
	start = datetime.date(day.year, first_month, 1)
	if first_month == 10:
		end = datetime.date(day.year, 12, 31)
	else:
		end = datetime.date(day.year, first_month + 3, 1) - datetime.timedelta(days=1)
	return start, end
