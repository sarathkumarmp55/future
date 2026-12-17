"""The appraisal flow: Not Started -> (employee) Self Submitted -> (appraiser) Appraiser Submitted -> (HR)
Completed, with HR sending back to the employee or the appraiser.

Every step loads the scorecard under a row lock, checks the caller itself (the appraisee cannot read their
own appraisal through permissions before it is Completed), saves with ignore_permissions and from_flow
(the controller refuses status, rating and total changes from anywhere else) and notifies. Not
whitelisted: the Desk wrappers are in desk.py, the mobile endpoints call these with the signed-in user."""

import frappe
from frappe import _
from frappe.utils import cint, getdate, now_datetime, nowdate

from future.hr.performance import notify, policy, scoring
from future.mobile.utils.files import own_private_file

DOCTYPE = "Performance Appraisal"
NOT_STARTED = "Not Started"
SELF_SUBMITTED = "Self Submitted"
APPRAISER_SUBMITTED = "Appraiser Submitted"
COMPLETED = "Completed"
IN_PROGRESS = "In Progress"
# comment key -> label; stored as self_<key> / appraiser_<key>
COMMENTS = {
	"key_achievements": "Key Achievements",
	"areas_for_improvement": "Areas for Improvement",
	"training_required": "Training Required",
}
SEND_BACK = {"employee": NOT_STARTED, "appraiser": SELF_SUBMITTED}


# helpers


def _load(name: str):
	if not frappe.db.exists(DOCTYPE, name):
		frappe.throw(_("Appraisal {0} not found.").format(name), frappe.DoesNotExistError)
	doc = frappe.get_doc(DOCTYPE, name, for_update=True)
	doc.flags.from_flow = True
	return doc


def _save(doc) -> None:
	doc.flags.from_flow = True
	doc.save(ignore_permissions=True)


def _require_hr() -> None:
	if not policy.is_hr():
		frappe.throw(_("Only HR can do this."), frappe.PermissionError)


def _require_status(doc, *statuses: str) -> None:
	if doc.status not in statuses:
		frappe.throw(
			_("This appraisal is {0}; this step needs it to be {1}.").format(
				_(doc.status), _(" or ").join(_(s) for s in statuses)
			)
		)


def _require_owner(doc) -> None:
	if frappe.db.get_value("Employee", doc.employee, "user_id") != frappe.session.user:
		frappe.throw(_("This is not your appraisal."), frappe.PermissionError)


def _require_appraiser(doc) -> None:
	user = frappe.session.user
	if not user or user != notify.appraiser_user(doc):
		frappe.throw(_("You are not the appraiser of this appraisal."), frappe.PermissionError)


def _require_window(doc) -> None:
	if not window_open(doc):
		frappe.throw(_("The appraisal window of {0} is not open.").format(doc.appraisal_cycle))


def window_open(doc) -> bool:
	"""The cycle is In Progress and today is within its start and end dates (both included)."""
	cycle = frappe.db.get_value(
		"Appraisal Cycle", doc.appraisal_cycle, ["status", "start_date", "end_date"], as_dict=True
	)
	if not cycle or cycle.status != IN_PROGRESS or not (cycle.start_date and cycle.end_date):
		return False
	return getdate(cycle.start_date) <= getdate(nowdate()) <= getdate(cycle.end_date)


def _apply(doc, who: str, ratings: dict | None, comments: dict | None) -> None:
	"""Set this side's ratings (row name -> 1-5; 0 or empty clears) and comments."""
	rows = {row.name: row for row in doc.rows}
	for row_name, value in (ratings or {}).items():
		if row_name not in rows:
			frappe.throw(_("Row {0} is not on this appraisal.").format(row_name))
		rating = _rating(value)
		rows[row_name].set(f"{who}_rating", rating)
	for key, value in (comments or {}).items():
		if key not in COMMENTS:
			frappe.throw(_("Unknown comment: {0}").format(key))
		doc.set(f"{who}_{key}", (value or "").strip())


def _attachment(doc, field: str, url: str) -> str:
	"""A report URL from the caller: their own private upload, unattached or already on this appraisal
	(the value already there is kept as is); empty clears it."""
	url = (url or "").strip()
	if url and url != doc.get(field):
		own_private_file(
			url, (DOCTYPE, doc.name), _("Attach a file you uploaded yourself as a private file.")
		)
	return url


def _rating(value) -> int:
	"""A whole number from 1 to 5 (4.0 and "4" too); 0, None or empty clears (0). A fraction such as
	3.7 is refused, not cut down."""
	if value in (None, ""):
		return 0
	try:
		number = float(value)
	except (TypeError, ValueError):
		number = 0.5  # not a number: refused below
	if not number.is_integer() or (number and int(number) not in scoring.RATINGS):
		frappe.throw(_("A rating is a whole number from 1 to 5."))
	return int(number)


def _require_complete(doc, who: str) -> None:
	unrated = [str(row.idx) for row in doc.rows if cint(row.get(f"{who}_rating")) not in scoring.RATINGS]
	if unrated:
		frappe.throw(_("Rate every indicator before submitting (rows {0}).").format(", ".join(unrated)))
	missing = [_(label) for key, label in COMMENTS.items() if not (doc.get(f"{who}_{key}") or "").strip()]
	if missing:
		frappe.throw(_("Fill in {0} before submitting.").format(", ".join(missing)))


# creating scorecards


def create_scorecards(cycle: str) -> dict:
	"""One Performance Appraisal per appraisee of the cycle whose designation has a template, rows copied
	from it. Idempotent: an appraisee who already has one is skipped. HR only. Announces the window to
	the new ones when the cycle is already In Progress."""
	policy.require_enabled("performance")
	_require_hr()
	return _create_and_open(cycle, announce_not_started=False)


def _create_and_open(cycle: str, announce_not_started: bool) -> dict:
	"""Create, then announce the window: to every appraisee not yet started when the cycle has just gone
	In Progress, else to the new ones while it is In Progress."""
	result = _create(cycle)
	if announce_not_started:
		names = frappe.get_all(DOCTYPE, {"appraisal_cycle": cycle, "status": NOT_STARTED}, pluck="name")
	elif frappe.db.get_value("Appraisal Cycle", cycle, "status") == IN_PROGRESS:
		names = result["created"]
	else:
		names = []
	for name in names:
		notify.window_open(frappe.get_doc(DOCTYPE, name))
	return result


def _create(cycle: str) -> dict:
	result = {"created": [], "no_template": [], "no_appraiser": []}
	appraisees = frappe.get_all(
		"Appraisee",
		filters={"parent": cycle, "parenttype": "Appraisal Cycle"},
		pluck="employee",
		order_by="idx",
	)
	for employee in dict.fromkeys(e for e in appraisees if e):
		if frappe.db.exists(DOCTYPE, {"employee": employee, "appraisal_cycle": cycle}):
			continue
		template = policy.template_for(frappe.db.get_value("Employee", employee, "designation"))
		if not template:
			result["no_template"].append(employee)
			continue
		appraiser = policy.appraiser_for(employee)
		if not appraiser:
			result["no_appraiser"].append(employee)
		rows = frappe.get_all(
			"Scorecard Template Row",
			filters={"parent": template, "parenttype": policy.TEMPLATE},
			fields=["section", "indicator", "description", "weight"],
			order_by="idx",
		)
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"employee": employee,
				"appraisal_cycle": cycle,
				"template": template,
				"appraiser": appraiser,
				"appraiser_user": appraiser and frappe.db.get_value("Employee", appraiser, "user_id"),
				"status": NOT_STARTED,
				"rows": rows,
			}
		)
		doc.flags.from_flow = True
		doc.insert(ignore_permissions=True)
		result["created"].append(doc.name)
	return result


def queue_scorecards(cycle: str) -> None:
	"""Desk "Create Scorecards": the same as create_scorecards, in the background (a large cycle makes
	hundreds of documents and notifications). HR only; the result comes to HR on screen when done."""
	policy.require_enabled("performance")
	_require_hr()
	_enqueue(cycle, announce_not_started=False)


def on_cycle_update(doc, method=None) -> None:
	"""Appraisal Cycle on_update: going In Progress creates the scorecards and opens the window for every
	appraisee not yet started, in the background. Does nothing while Performance is switched off (the
	cycle still saves)."""
	if doc.status != IN_PROGRESS or not doc.has_value_changed("status"):
		return
	if not cint(policy.settings().performance_enabled):
		return
	_enqueue(doc.name, announce_not_started=True)


def _enqueue(cycle: str, announce_not_started: bool) -> None:
	"""After the cycle's save commits; one job per cycle at a time (creating is idempotent anyway).
	Run at once in tests."""
	now = bool(frappe.flags.in_test)
	frappe.enqueue(
		"future.hr.performance.flow.build_scorecards",
		queue="long",
		job_id=f"performance-scorecards::{cycle}",
		deduplicate=not now,
		enqueue_after_commit=not now,
		now=now,
		cycle=cycle,
		user=frappe.session.user,
		announce_not_started=announce_not_started,
	)
	frappe.msgprint(
		_("Scorecards are being created. You will see the result here when it is done."),
		title=_("Scorecards"),
		indicator="blue",
	)


def build_scorecards(cycle: str, user: str, announce_not_started: bool = False) -> dict:
	"""The background job of queue_scorecards and on_cycle_update; tells user the result."""
	result = _create_and_open(cycle, announce_not_started)
	_report(result, user)
	return result


def _report(result: dict, user: str) -> None:
	"""Tell the user (HR, on their open Desk) how many scorecards were made and who got none or no
	appraiser."""
	lines = [_("{0} scorecard(s) created.").format(len(result["created"]))]
	if result["no_template"]:
		lines.append(
			_("No scorecard template for the designation of: {0}").format(", ".join(result["no_template"]))
		)
	if result["no_appraiser"]:
		lines.append(
			_("No reporting manager or HOD (set the appraiser): {0}").format(
				", ".join(result["no_appraiser"])
			)
		)
	message = {"message": "<br>".join(lines), "title": _("Scorecards")}
	frappe.publish_realtime("msgprint", message, user=user, after_commit=True)


# the employee


def save_self(name: str, ratings: dict[str, int], comments: dict, report: str | None) -> None:
	policy.require_enabled("performance")
	doc = _load(name)
	_require_owner(doc)
	_require_status(doc, NOT_STARTED)
	_require_window(doc)
	_apply(doc, "self", ratings, comments)
	if report is not None:
		doc.self_report = _attachment(doc, "self_report", report)
	_save(doc)


def submit_self(name: str) -> None:
	policy.require_enabled("performance")
	doc = _load(name)
	_require_owner(doc)
	_require_status(doc, NOT_STARTED)
	_require_window(doc)
	_require_complete(doc, "self")
	if not doc.self_report:
		frappe.throw(_("Attach your self-appraisal report before submitting."))
	doc.status = SELF_SUBMITTED
	doc.self_submitted_on = now_datetime()
	_save(doc)
	notify.ready_for_appraiser(doc)


# the appraiser


def save_appraiser(name: str, ratings: dict[str, int], comments: dict, document: str | None) -> None:
	policy.require_enabled("performance")
	doc = _load(name)
	_require_appraiser(doc)
	_require_status(doc, SELF_SUBMITTED)
	_require_window(doc)
	_apply(doc, "appraiser", ratings, comments)
	if document is not None:
		doc.appraiser_document = _attachment(doc, "appraiser_document", document)
	_save(doc)


def submit_appraiser(name: str) -> None:
	policy.require_enabled("performance")
	doc = _load(name)
	_require_appraiser(doc)
	_require_status(doc, SELF_SUBMITTED)
	_require_window(doc)
	_require_complete(doc, "appraiser")
	doc.status = APPRAISER_SUBMITTED
	doc.appraiser_submitted_on = now_datetime()
	_save(doc)
	notify.evaluated(doc)


# HR


def send_back(name: str, to: str, reason: str) -> None:
	"""to "employee": back to Not Started (from Self or Appraiser Submitted); to "appraiser": back to Self
	Submitted (from Appraiser Submitted). The reason is required and goes to that person."""
	policy.require_enabled("performance")
	_require_hr()
	if to not in SEND_BACK:
		frappe.throw(_("Send back to employee or appraiser."))
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("A reason is required to send an appraisal back."))
	doc = _load(name)
	if to == "employee":
		_require_status(doc, SELF_SUBMITTED, APPRAISER_SUBMITTED)
	else:
		_require_status(doc, APPRAISER_SUBMITTED)
	doc.status = SEND_BACK[to]
	doc.sent_back_reason = reason
	_save(doc)
	doc.add_comment("Comment", _("Sent back to the {0}: {1}").format(_(to), reason))
	user = notify.employee_user(doc) if to == "employee" else notify.appraiser_user(doc)
	notify.sent_back(doc, user, reason)


def complete(name: str, remarks: str) -> None:
	policy.require_enabled("performance")
	_require_hr()
	remarks = (remarks or "").strip()
	if not remarks:
		frappe.throw(_("HR remarks are required to complete an appraisal."))
	doc = _load(name)
	_require_status(doc, APPRAISER_SUBMITTED)
	doc.status = COMPLETED
	doc.hr_remarks = remarks
	doc.completed_on = now_datetime()
	_save(doc)
	notify.completed(doc)


def set_appraiser(name: str, employee: str) -> None:
	"""HR names the appraiser while the evaluation is still to come. One already due to evaluate is told."""
	policy.require_enabled("performance")
	_require_hr()
	doc = _load(name)
	_require_status(doc, NOT_STARTED, SELF_SUBMITTED)
	row = employee and frappe.db.get_value("Employee", employee, ["status", "user_id"], as_dict=True)
	if not row:
		frappe.throw(_("Employee {0} not found.").format(employee or ""))
	if row.status != "Active":
		frappe.throw(_("{0} is not an active employee.").format(employee))
	if not row.user_id:
		frappe.throw(_("{0} has no user to sign in with, so cannot appraise.").format(employee))
	if employee == doc.employee:
		frappe.throw(_("An employee cannot appraise themself."))
	if employee == doc.appraiser:
		return
	doc.appraiser = employee
	doc.appraiser_user = row.user_id
	_save(doc)
	doc.add_comment("Comment", _("Appraiser set to {0}.").format(employee))
	if doc.status == SELF_SUBMITTED:
		notify.ready_for_appraiser(doc)
