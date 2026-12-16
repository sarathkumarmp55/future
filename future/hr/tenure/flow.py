"""Recommendation and HR decision of a Tenure Review.

Same shape as future/hr/resignation/flow.py: every step loads the review under a row lock, checks the
caller, saves with ignore_permissions and leaves a neutral timeline comment (no decision, no remark)."""

import frappe
from frappe import _
from frappe.utils import cint, getdate, nowdate

from future.hr.tenure import daily, notify, policy

OPEN = ("Open", "Pending HR Decision")
NO_CHANGE_NOTE = "Start a separation from the Employee if needed."


def _load(name: str):
	doc = frappe.get_doc("Tenure Review", name, for_update=True)
	doc.flags.from_flow = True  # the controller refuses these changes from anywhere else
	return doc


def _require_manager() -> None:
	if not set(frappe.get_roles()) & {"HR Manager"}:
		frappe.throw(_("Only an HR Manager can do this."), frappe.PermissionError)


def require_enabled() -> None:
	if not cint(policy.settings().tenure_enabled):
		frappe.throw(_("Tenure Reviews is switched off in Future HR Settings."))


def _require_status(doc, *statuses: str) -> None:
	if doc.status not in statuses:
		frappe.throw(
			_("This review is {0}; this step needs it to be {1}.").format(
				_(doc.status), _(" or ").join(_(s) for s in statuses)
			)
		)


def _require_not_own(doc) -> None:
	if frappe.db.get_value("Employee", doc.employee, "user_id") == frappe.session.user:
		frappe.throw(_("You cannot act on your own review."), frappe.PermissionError)


# recommendation


def recommend(name: str, user: str, decision: str, remark: str = "") -> None:
	"""The current recommender's answer: decision is "approve" (Recommended) or "reject" (Not Recommended).

	Not whitelisted; the mobile API calls it with the signed-in user."""
	if decision not in ("approve", "reject"):
		frappe.throw(_("Decision must be approve or reject."))
	remark = (remark or "").strip()
	if decision == "reject" and not remark:
		frappe.throw(_("A remark is required when not recommending."))
	doc = _load(name)
	_require_status(doc, "Open")
	if doc.rm_recommendation == "Pending":
		step, expected = "rm", doc.rm_user
	elif doc.hod_recommendation == "Pending":
		step, expected = "hod", doc.hod_user
	else:
		frappe.throw(_("No recommendation is pending."))
	if not user or user != expected:
		frappe.throw(_("It is not your turn to recommend."), frappe.PermissionError)
	doc.set(f"{step}_recommendation", "Recommended" if decision == "approve" else "Not Recommended")
	doc.set(f"{step}_remark", remark)
	next_user = doc.hod_user if step == "rm" and doc.hod_recommendation == "Pending" else None
	if not next_user:
		doc.status = "Pending HR Decision"
	doc.save(ignore_permissions=True)
	label = _("the reporting manager") if step == "rm" else _("the HOD")
	doc.add_comment("Info", _("Recommendation recorded by {0}.").format(label))
	if next_user:
		notify.recommender(doc, next_user, notify.due_message(doc))
	else:
		notify.hr_managers(
			doc, _("{0}'s {1} review is ready for HR decision.").format(doc.employee_name, doc.review_type)
		)


# HR decision


def _valid_decisions(review_type: str) -> tuple[str, ...]:
	return (*policy.TERMINAL[review_type], policy.EXTEND[review_type])


def _apply_to_employee(doc, decision: str, new_date, new_employment_type) -> None:
	"""Through the doc API so that Employee validation runs. Extend and the 'not' decisions change nothing."""
	fields = {}
	if decision in ("Confirm", "Complete training"):
		fields["final_confirmation_date"] = doc.milestone_date
		if decision == "Complete training" and new_employment_type:
			fields["employment_type"] = new_employment_type
	elif decision == "Renew":
		fields["contract_end_date"] = new_date
	if not fields:
		return
	employee = frappe.get_doc("Employee", doc.employee)
	employee.update(fields)
	employee.save(ignore_permissions=True)


@frappe.whitelist()
def hr_decide(name: str, decision: str, new_date=None, new_employment_type=None, remark: str = "") -> None:
	_require_manager()
	doc = _load(name)
	_require_not_own(doc)
	_require_status(doc, *OPEN)
	if decision not in _valid_decisions(doc.review_type):
		frappe.throw(
			_("{0} is not a decision for a {1} review.").format(_(decision or ""), _(doc.review_type))
		)
	extending = decision == policy.EXTEND[doc.review_type]
	if extending and (not new_date or getdate(new_date) <= getdate(doc.milestone_date)):
		frappe.throw(_("The new date must be after {0}.").format(frappe.utils.formatdate(doc.milestone_date)))
	_apply_to_employee(doc, decision, new_date, new_employment_type)
	for step in ("rm", "hod"):
		if doc.get(f"{step}_recommendation") == "Pending":
			doc.set(f"{step}_recommendation", "Skipped")
	doc.status = "Closed"
	doc.decision = decision
	doc.decision_date = getdate(nowdate())
	doc.new_date = getdate(new_date) if extending else None
	doc.new_employment_type = new_employment_type if decision == "Complete training" else None
	doc.hr_remark = remark
	doc.save(ignore_permissions=True)
	doc.add_comment("Info", _("Decision recorded: {0}.").format(_(decision)))
	if decision in policy.TERMINAL[doc.review_type] and decision not in ("Confirm", "Complete training"):
		doc.add_comment("Info", _(NO_CHANGE_NOTE))


@frappe.whitelist()
def cancel(name: str, reason: str) -> None:
	_require_manager()
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Please give a reason."))
	doc = _load(name)
	_require_status(doc, *OPEN)
	doc.status = "Cancelled"
	doc.cancel_reason = reason
	doc.save(ignore_permissions=True)
	doc.add_comment("Info", _("Review cancelled: {0}.").format(reason))


@frappe.whitelist()
def start_review(employee: str, review_type: str) -> str:
	"""Raise the review for the employee's current milestone of this type, even one before tenure_start_from
	(this is how HR works through the go-live backlog)."""
	_require_manager()
	require_enabled()
	if frappe.db.get_value("Employee", employee, "status") != "Active":
		frappe.throw(_("The employee is not active."))
	match = [m for m in policy.milestones(employee) if m.review_type == review_type]
	if not match:
		frappe.throw(_("No {0} milestone applies to this employee.").format(_(review_type)))
	milestone = match[0].milestone_date
	if frappe.db.exists(
		"Tenure Review",
		{
			"employee": employee,
			"review_type": review_type,
			"milestone_date": milestone,
			"status": ("!=", "Cancelled"),
		},
	):
		frappe.throw(_("A review already exists for this milestone."))
	return daily.create_review(employee, review_type, milestone)
