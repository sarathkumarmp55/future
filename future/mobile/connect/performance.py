"""Performance appraisal in the app: the caller's own scorecard (fill in, submit, history) and the
evaluations the caller is the appraiser of.

The appraisee cannot read their own appraisal through permissions before it is Completed (unless
appraisal_show_appraiser_before_completed is on), so the scorecard is loaded with ignore_permissions after
this module's own check (owner, appraiser, RM / HOD over them, HR, management), and the appraiser's
ratings, scores, totals and comments are left out of what the appraisee gets until then. Every write is
future.hr.performance.flow, which checks the caller itself. 403 "Not enabled" while Performance is off."""

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime

from future.hr.goals import appraisal as goals_appraisal
from future.hr.performance import flow, notify, permissions, policy, scoring
from future.mobile.connect.context import connect_api, current_employee

DOCTYPE = "Performance Appraisal"
FEATURE = "performance"
SUMMARY_FIELDS = (
	"name",
	"employee",
	"employee_name",
	"designation",
	"department",
	"appraisal_cycle",
	"status",
	"self_overall",
	"appraiser_overall",
	"self_submitted_on",
	"completed_on",
)


def rating_labels() -> list[dict]:
	return [{"value": value, "label": label} for value, label in scoring.RATINGS.items()]


# the caller's own


@connect_api(methods=["GET"])
def mine() -> dict:
	"""{appraisal: the current cycle's scorecard or None, window_open, ratings: the 1-5 labels}. The
	current one is that of the newest In Progress cycle, else the newest not yet Completed."""
	policy.require_enabled(FEATURE)
	name = _current(current_employee().name)
	appraisal = appraisal_dict(frappe.get_doc(DOCTYPE, name)) if name else None
	return {
		"appraisal": appraisal,
		"window_open": bool(appraisal and appraisal["window_open"]),
		"ratings": rating_labels(),
	}


@connect_api(methods=["GET"])
def history() -> list[dict]:
	"""The caller's Completed appraisals, newest first."""
	policy.require_enabled(FEATURE)
	rows = frappe.get_all(
		DOCTYPE,
		filters={"employee": current_employee().name, "status": flow.COMPLETED},
		fields=list(SUMMARY_FIELDS),
		order_by="completed_on desc, creation desc",
	)
	return [_summary(row) for row in rows]


@connect_api(methods=["POST"])
def save(name: str, ratings=None, comments=None, report: str | None = None) -> dict:
	"""The caller's own ratings ({row name: 1-5}), comments ({key_achievements, areas_for_improvement,
	training_required}) and self-appraisal report (a file the caller uploaded; None keeps it)."""
	flow.save_self(name, _json(ratings), _json(comments), report)
	return get(name)


@connect_api(methods=["POST"])
def submit(name: str) -> dict:
	flow.submit_self(name)
	return get(name)


# the appraiser


@connect_api(methods=["GET"])
def evaluations() -> list[dict]:
	"""The appraisals waiting for the caller's evaluation (Self Submitted, the caller the appraiser)."""
	policy.require_enabled(FEATURE)
	rows = frappe.get_all(
		DOCTYPE,
		filters={"appraiser_user": frappe.session.user, "status": flow.SELF_SUBMITTED},
		fields=list(SUMMARY_FIELDS),
		order_by="self_submitted_on asc, name asc",
	)
	return [_summary(row) for row in rows]


@connect_api(methods=["POST"])
def evaluate(name: str, ratings=None, comments=None, document: str | None = None) -> dict:
	flow.save_appraiser(name, _json(ratings), _json(comments), document)
	return get(name)


@connect_api(methods=["POST"])
def submit_evaluation(name: str) -> dict:
	flow.submit_appraiser(name)
	return get(name)


# reading one


@connect_api(methods=["GET"])
def get(name: str) -> dict:
	"""One appraisal the caller may see: their own (appraiser's side hidden until Completed unless the
	setting shows it), one they appraise, their reportees' / department's, or any for HR and management."""
	policy.require_enabled(FEATURE)
	if not frappe.db.exists(DOCTYPE, name):
		frappe.throw(_("Appraisal {0} not found.").format(name), frappe.DoesNotExistError)
	doc = frappe.get_doc(DOCTYPE, name)
	user = frappe.session.user
	if not _may_read(doc, user):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return appraisal_dict(doc)


def _may_read(doc, user: str) -> bool:
	if permissions._unrestricted(user) or policy.is_management(user):
		return True
	return permissions._in_scope(doc, user)


# the dicts


def appraisal_dict(doc) -> dict:
	user = frappe.session.user
	own = frappe.db.get_value("Employee", doc.employee, "user_id") == user
	visible = not own or doc.status == flow.COMPLETED or not permissions._hides_own()
	window = flow.window_open(doc)
	cycle = frappe.db.get_value(
		"Appraisal Cycle",
		doc.appraisal_cycle,
		["cycle_name", "start_date", "end_date", "status"],
		as_dict=True,
	)
	appraiser_user = notify.appraiser_user(doc)
	return {
		"name": doc.name,
		"employee": doc.employee,
		"employee_name": doc.employee_name,
		"designation": doc.designation,
		"department": doc.department,
		"cycle": {
			"name": doc.appraisal_cycle,
			"title": cycle.cycle_name if cycle else doc.appraisal_cycle,
			"start_date": str(cycle.start_date) if cycle and cycle.start_date else None,
			"end_date": str(cycle.end_date) if cycle and cycle.end_date else None,
			"status": cycle.status if cycle else None,
		},
		"status": doc.status,
		"window_open": window,
		"appraiser": doc.appraiser,
		"appraiser_name": (
			frappe.db.get_value("Employee", doc.appraiser, "employee_name") if doc.appraiser else None
		),
		"quantitative_weight": flt(policy.settings().appraisal_quantitative_weight),
		"is_mine": own,
		"can_edit": own and doc.status == flow.NOT_STARTED and window,
		"can_evaluate": bool(user and user == appraiser_user)
		and doc.status == flow.SELF_SUBMITTED
		and window,
		"appraiser_visible": visible,
		"goals": goals_appraisal.goals_for(doc),
		"rows": [_row(row, visible) for row in doc.rows],
		"self_review": _review(doc, "self", "report"),
		"appraiser_review": _review(doc, "appraiser", "document") if visible else None,
		"hr_remarks": (doc.hr_remarks or None) if doc.status == flow.COMPLETED else None,
		"completed_on": _stamp(doc.completed_on),
		# a reason sent back to the appraiser is not the appraisee's to read
		"sent_back_reason": (
			(doc.sent_back_reason or None) if (not own or doc.status == flow.NOT_STARTED) else None
		),
	}


def _row(row, visible: bool) -> dict:
	return {
		"name": row.name,
		"section": row.section,
		"indicator": row.indicator,
		"description": row.description or None,
		"weight": flt(row.weight),
		"self_rating": cint(row.self_rating) or None,
		"self_score": flt(row.self_score) if cint(row.self_rating) else None,
		"appraiser_rating": (cint(row.appraiser_rating) or None) if visible else None,
		"appraiser_score": (flt(row.appraiser_score) if visible and cint(row.appraiser_rating) else None),
		"linked_goal": row.linked_goal or None,
	}


def _review(doc, who: str, attachment: str) -> dict:
	return {
		"quantitative": flt(doc.get(f"{who}_quantitative")),
		"qualitative": flt(doc.get(f"{who}_qualitative")),
		"overall": flt(doc.get(f"{who}_overall")),
		**{key: doc.get(f"{who}_{key}") or None for key in flow.COMMENTS},
		attachment: doc.get(f"{who}_{attachment}") or None,
		"submitted_on": _stamp(doc.get(f"{who}_submitted_on")),
	}


def _summary(row) -> dict:
	"""A list row. The appraiser's overall only when the appraisal is Completed or the reader is not the
	appraisee (the lists are the caller's Completed ones and the ones they evaluate)."""
	cycle = frappe.db.get_value(
		"Appraisal Cycle", row.appraisal_cycle, ["cycle_name", "start_date", "end_date"], as_dict=True
	)
	return {
		"name": row.name,
		"employee": row.employee,
		"employee_name": row.employee_name,
		"designation": row.designation,
		"department": row.department,
		"cycle": row.appraisal_cycle,
		"cycle_title": cycle.cycle_name if cycle else row.appraisal_cycle,
		"start_date": str(cycle.start_date) if cycle and cycle.start_date else None,
		"end_date": str(cycle.end_date) if cycle and cycle.end_date else None,
		"status": row.status,
		"self_overall": flt(row.self_overall),
		"appraiser_overall": flt(row.appraiser_overall) if row.status == flow.COMPLETED else None,
		"self_submitted_on": _stamp(row.self_submitted_on),
		"completed_on": _stamp(row.completed_on),
	}


def _current(employee: str) -> str | None:
	rows = frappe.db.sql(
		"""
		select pa.name
		from `tabPerformance Appraisal` pa
		left join `tabAppraisal Cycle` c on c.name = pa.appraisal_cycle
		where pa.employee = %(employee)s
			and (c.status = 'In Progress' or pa.status != %(completed)s)
		order by (c.status = 'In Progress') desc, c.start_date desc, pa.creation desc
		limit 1
		""",
		{"employee": employee, "completed": flow.COMPLETED},
	)
	return rows[0][0] if rows else None


def _json(value) -> dict:
	if value in (None, ""):
		return {}
	return frappe.parse_json(value) or {}


def _stamp(value) -> str | None:
	return get_datetime(value).strftime("%Y-%m-%d %H:%M:%S") if value else None
