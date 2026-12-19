"""Goals in the Performance Appraisal: the appraisee's goals ending inside the cycle, with the overall score."""

import frappe
from frappe.utils import cint, flt

from future.hr.goals import scoring
from future.hr.performance.policy import settings

FIELDS = (
	"name",
	"goal_name",
	"status",
	"progress",
	"start_date",
	"end_date",
	"custom_target_value",
	"custom_achieved_value",
	"custom_weight",
	"custom_result",
)


def goals_for(doc) -> dict:
	"""Goals of the appraisal's employee whose end date falls in the cycle (Archived left out)."""
	empty = {"from": None, "to": None, "score": None, "weight_total": 0.0, "goals": []}
	if not cint(settings().get("goals_enabled")) or not doc.get("employee") or not doc.get("appraisal_cycle"):
		return empty
	cycle = frappe.db.get_value(
		"Appraisal Cycle", doc.appraisal_cycle, ["start_date", "end_date"], as_dict=True
	)
	if not cycle or not cycle.start_date or not cycle.end_date:
		return empty
	goals = frappe.get_all(
		"Goal",
		filters={
			"employee": doc.employee,
			"status": ("!=", "Archived"),
			"end_date": ("between", [cycle.start_date, cycle.end_date]),
		},
		fields=FIELDS,
		order_by="end_date asc, creation asc",
	)
	amber = scoring.amber_gap()
	total = scoring.score(goals)
	return {
		"from": str(cycle.start_date),
		"to": str(cycle.end_date),
		"score": total["score"],
		"weight_total": total["weight_total"],
		"goals": [
			{
				"name": g.name,
				"goal_name": g.goal_name,
				"target_value": flt(g.custom_target_value),
				"achieved_value": flt(g.custom_achieved_value),
				"weight": flt(g.custom_weight),
				"result": g.custom_result or None,
				"rag": scoring.rag(g, amber=amber),
			}
			for g in goals
		],
	}


def set_onload(doc, method=None):
	"""The Desk form's "Goals in this period" section (future/future/doctype/performance_appraisal)."""
	if doc.is_new():
		return
	doc.set_onload("goals_in_period", goals_for(doc))
