"""Review, recommendation and HR decision of a Resignation.

Every transition loads the document under a row lock, checks the caller's role (or identity) and the
current status, saves with ignore_permissions (the permlevel-1 fields are HR's, written here on the
caller's behalf) and leaves a timeline comment. Each returns the updated document as a dict, with the
fields the caller may not read stripped."""

import frappe
from frappe import _
from frappe.utils import cint, getdate, now_datetime

from future.hr.resignation import notify, policy

HR_ROLES = ("HR Manager", "HR User")
OPEN_FOR_DECISION = ("Under Review", "Pending Approval")
LWD_EDITABLE = ("Approved", "Notice Period", "Exit Clearance")
# the skip reasons policy.recommenders gives, as written on the timeline at insert
SKIP_REASONS = (
	"No reporting manager set",
	"Reporting manager is not active",
	"Reporting manager has no user account",
	"No HOD set for the department",
	"Employee is their own HOD",
	"HOD is the same as the reporting manager",
	"HOD is not active",
	"HOD has no user account",
)


# helpers


def _load(name: str):
	doc = frappe.get_doc("Resignation", name, for_update=True)
	doc.flags.from_flow = True  # the controller refuses these changes from anywhere else
	return doc


def _require_not_own(doc) -> None:
	if _employee_user(doc) == frappe.session.user:
		frappe.throw(_("You cannot act on your own resignation."), frappe.PermissionError)


def _has_role(*roles: str) -> bool:
	return bool(set(frappe.get_roles()) & set(roles))


def _require_hr() -> None:
	if not _has_role(*HR_ROLES):
		frappe.throw(_("Only HR can do this."), frappe.PermissionError)


def _require_manager() -> None:
	if not _has_role("HR Manager"):
		frappe.throw(_("Only an HR Manager can do this."), frappe.PermissionError)


def _require_status(doc, *statuses: str) -> None:
	if doc.status not in statuses:
		frappe.throw(
			_("This resignation is {0}; this step needs it to be {1}.").format(
				_(doc.status), _(" or ").join(_(s) for s in statuses)
			)
		)


def _save(doc, comment: str) -> dict:
	doc.save(ignore_permissions=True)
	doc.add_comment("Info", comment)
	return _out(doc)


def _out(doc) -> dict:
	doc.reload()
	doc.apply_fieldlevel_read_permissions()
	return doc.as_dict()


def _employee_user(doc) -> str | None:
	return frappe.db.get_value("Employee", doc.employee, "user_id")


def _skip_reasons(doc) -> list[str]:
	return frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": "Resignation",
			"reference_name": doc.name,
			"comment_type": "Info",
			"content": ("in", SKIP_REASONS),
		},
		pluck="content",
		order_by="creation asc",
	)


def _to_pending_approval(doc) -> None:
	"""Both recommendation steps are done or skipped: HR Managers decide."""
	doc.status = "Pending Approval"
	text = _("{0} resigned and is ready for your decision.").format(doc.employee_name)
	if doc.rm_recommendation == "Skipped" or doc.hod_recommendation == "Skipped":
		reasons = _skip_reasons(doc)
		if reasons:
			text += " " + _("Skipped: {0}.").format("; ".join(reasons))
	doc.flags.notify = (notify.hr_users(managers_only=True), text)


def _flush_notify(doc) -> None:
	pending = doc.flags.pop("notify", None)
	if pending:
		notify.notify(pending[0], pending[1], doc)


def _ask_next_recommender(doc) -> None:
	"""Notify the first recommender who is still Pending; none left means Pending Approval."""
	if doc.rm_recommendation == "Pending":
		doc.flags.notify = (
			[doc.rm_user],
			_("{0} has resigned. Please give your recommendation.").format(doc.employee_name),
		)
	elif doc.hod_recommendation == "Pending":
		doc.flags.notify = (
			[doc.hod_user],
			_("{0} has resigned. Please give your recommendation.").format(doc.employee_name),
		)
	else:
		_to_pending_approval(doc)


def _run(doc, comment: str) -> dict:
	out = _save(doc, comment)
	_flush_notify(doc)
	return out


# review


@frappe.whitelist()
def start_review(name: str) -> dict:
	_require_hr()
	doc = _load(name)
	_require_not_own(doc)
	_require_status(doc, "Submitted")
	doc.status = "Under Review"
	return _run(doc, _("Review started."))


@frappe.whitelist()
def request_clarification(name: str, question: str) -> dict:
	_require_hr()
	question = (question or "").strip()
	if not question:
		frappe.throw(_("Please write the question."))
	doc = _load(name)
	_require_not_own(doc)
	_require_status(doc, *OPEN_FOR_DECISION)
	doc.append(
		"clarifications",
		{"question": question, "asked_by": frappe.session.user, "asked_at": now_datetime()},
	)
	doc.flags.notify = (
		[_employee_user(doc)],
		_("HR has a question about your resignation. Please reply."),
	)
	return _run(doc, _("HR asked for a clarification."))


@frappe.whitelist()
def answer_clarification(name: str, row: str, answer: str) -> dict:
	doc = _load(name)
	if not _employee_user(doc) or frappe.session.user != _employee_user(doc):
		frappe.throw(_("Only the employee can answer."), frappe.PermissionError)
	_require_status(doc, *OPEN_FOR_DECISION)
	answer = (answer or "").strip()
	if not answer:
		frappe.throw(_("Please write your answer."))
	match = [r for r in doc.clarifications if r.name == row or str(r.idx) == str(row)]
	if not match:
		frappe.throw(_("Clarification not found."))
	target = match[0]
	if target.answer:
		frappe.throw(_("This question is already answered."))
	target.answer = answer
	target.answered_at = now_datetime()
	doc.flags.notify = (
		notify.hr_users(),
		_("{0} replied to your question about the resignation.").format(doc.employee_name),
	)
	return _run(doc, _("Employee answered a clarification."))


# recommendation


@frappe.whitelist()
def send_for_recommendation(name: str) -> dict:
	_require_hr()
	doc = _load(name)
	_require_not_own(doc)
	_require_status(doc, "Under Review")
	if doc.sent_for_recommendation:
		frappe.throw(_("Already sent for recommendation."))
	doc.sent_for_recommendation = 1
	_ask_next_recommender(doc)
	return _run(doc, _("Sent for recommendation."))


def recommend(name: str, user: str, decision: str, remark: str = "") -> dict:
	"""The current recommender's answer: decision is "approve" (Recommended) or "reject" (Not Recommended).

	Not whitelisted; the mobile API calls it with the signed-in user."""
	if decision not in ("approve", "reject"):
		frappe.throw(_("Decision must be approve or reject."))
	remark = (remark or "").strip()
	if decision == "reject" and not remark:
		frappe.throw(_("A remark is required when not recommending."))
	doc = _load(name)
	_require_status(doc, "Under Review")
	if not doc.sent_for_recommendation:
		frappe.throw(_("This resignation has not been sent for recommendation."))
	if doc.rm_recommendation == "Pending":
		step, expected = "rm", doc.rm_user
	elif doc.hod_recommendation == "Pending":
		step, expected = "hod", doc.hod_user
	else:
		frappe.throw(_("No recommendation is pending."))
	if not user or user != expected:
		frappe.throw(_("It is not your turn to recommend."), frappe.PermissionError)
	value = "Recommended" if decision == "approve" else "Not Recommended"
	doc.set(f"{step}_recommendation", value)
	doc.set(f"{step}_remark", remark)
	doc.set(f"{step}_at", now_datetime())
	_ask_next_recommender(doc)
	# the timeline is the employee's to read too: no decision, no remark
	label = _("the reporting manager") if step == "rm" else _("the HOD")
	return _run(doc, _("Recommendation recorded by {0}.").format(label))


# HR decision


def _terms(doc, notice_days, lwd, waive) -> tuple[int, object]:
	"""(notice_days, lwd): the field sent wins; lwd over notice_days; else the policy value."""
	if cint(waive):
		return 0, getdate(lwd) if lwd else getdate(doc.resignation_date)
	if lwd:
		return policy.notice_from_lwd(doc.resignation_date, lwd), getdate(lwd)
	if notice_days not in (None, ""):
		days = cint(notice_days)
		return days, policy.calc_lwd(doc.resignation_date, days)
	days = policy.notice_days_for(doc.employee)
	return days, policy.calc_lwd(doc.resignation_date, days)


def _check_lwd(doc, lwd) -> None:
	if getdate(lwd) < getdate(doc.resignation_date):
		frappe.throw(_("Last Working Day cannot be before the Resignation Date."))


def _sync_employee(doc) -> None:
	"""The Employee's own notice fields. db.set_value skips Employee validate; the status is not touched."""
	frappe.db.set_value(
		"Employee",
		doc.employee,
		{
			"resignation_letter_date": doc.resignation_date,
			"notice_number_of_days": doc.notice_days,
			"relieving_date": doc.lwd,
			"reason_for_leaving": doc.reason,
		},
	)


def _after_waive(doc) -> None:
	"""Notice waived: straight to exit clearance (a system call, no role check)."""
	# local import: exit imports flow
	from future.hr.resignation.exit import _begin_clearance

	_begin_clearance(_load(doc.name))


@frappe.whitelist()
def preview_notice(name: str) -> dict:
	_require_hr()
	doc = frappe.get_doc("Resignation", name)
	days = policy.notice_days_for(doc.employee)
	return {
		"policy_notice_days": days,
		"notice_days": days,
		"lwd": policy.calc_lwd(doc.resignation_date, days),
	}


@frappe.whitelist()
def approve(name: str, notice_days=None, lwd=None, waive=0, hr_remark: str = "") -> dict:
	_require_manager()
	doc = _load(name)
	_require_not_own(doc)
	_require_status(doc, *OPEN_FOR_DECISION)
	days, last_day = _terms(doc, notice_days, lwd, waive)
	_check_lwd(doc, last_day)
	doc.policy_notice_days = policy.notice_days_for(doc.employee)
	doc.notice_days = days
	doc.notice_waived = 1 if cint(waive) else 0
	doc.lwd = last_day
	doc.hr_remark = hr_remark
	doc.decided_by = frappe.session.user
	doc.decided_at = now_datetime()
	doc.status = "Approved"
	doc.flags.notify = (
		[_employee_user(doc)],
		_("Your resignation is approved. Notice: {0} days. Last working day: {1}.").format(
			days, frappe.utils.formatdate(last_day)
		),
	)
	out = _run(doc, _("Approved. Notice {0} days, last working day {1}.").format(days, last_day))
	_sync_employee(doc)
	if cint(waive):
		_after_waive(doc)
		out = _out(doc)
	return out


@frappe.whitelist()
def reject(name: str, hr_remark: str) -> dict:
	_require_manager()
	if not (hr_remark or "").strip():
		frappe.throw(_("A remark is required to reject."))
	doc = _load(name)
	_require_not_own(doc)
	_require_status(doc, *OPEN_FOR_DECISION)
	doc.hr_remark = hr_remark
	doc.decided_by = frappe.session.user
	doc.decided_at = now_datetime()
	doc.status = "Rejected"
	doc.flags.notify = (
		[_employee_user(doc)],
		_("Your resignation was not accepted. Please contact HR."),
	)
	return _run(doc, _("Rejected."))


@frappe.whitelist()
def update_lwd(name: str, lwd=None, notice_days=None) -> dict:
	_require_manager()
	if not lwd and notice_days in (None, ""):
		frappe.throw(_("Give a last working day or a notice period."))
	doc = _load(name)
	_require_not_own(doc)
	_require_status(doc, *LWD_EDITABLE)
	if lwd:
		last_day = getdate(lwd)
		days = policy.notice_from_lwd(doc.resignation_date, last_day)
	else:
		days = cint(notice_days)
		last_day = policy.calc_lwd(doc.resignation_date, days)
	_check_lwd(doc, last_day)
	doc.lwd = last_day
	doc.notice_days = days
	if days > 0 or getdate(last_day) > getdate(doc.resignation_date):
		doc.notice_waived = 0
	doc.flags.notify = (
		[_employee_user(doc)],
		_("Your last working day is now {0}. Notice: {1} days.").format(
			frappe.utils.formatdate(last_day), days
		),
	)
	out = _run(doc, _("Last working day changed to {0} (notice {1} days).").format(last_day, days))
	_sync_employee(doc)
	# the separation's boarding_begins_on stays the day clearance started: HRMS dates the tasks from it
	return out
