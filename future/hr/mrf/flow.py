"""The MRF flow on HRMS Job Requisition.

Pending -> HR Manager: Approve ("Open & Approved"; the TAT clock starts once, at the first approval),
Ask clarification ("Clarification Requested"; the requester answers -> Pending) or Reject (reason
required). An approved requisition can still be asked about; its TAT due date stays the one fixed at the
first approval, whatever happens to the TAT rules later.

Every entry point refuses with 403 "Not enabled" while MRF is switched off. Writes go through here with
ignore_permissions after this module's own checks (future.hr.mrf.permissions)."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, getdate, now_datetime, today

from future.hr.mrf import notify, permissions, policy
from future.hr.performance.policy import require_enabled, settings
from future.mobile.utils.session import get_session_employee

DOCTYPE = "Job Requisition"
PENDING = "Pending"
APPROVED = "Open & Approved"
CLARIFY = "Clarification Requested"
REJECTED = "Rejected"
REPLACEMENT = "Replacement"
FILLED = "Filled"
# set only by approve / ask_clarification / reject
DECISION_STATUSES = (APPROVED, CLARIFY, REJECTED)
# what the requester gives (everything else is filled here)
FIELDS = (
	"department",
	"designation",
	"no_of_positions",
	"reason_for_requesting",
	"custom_work_location",
	"custom_mrf_type",
	"custom_replacement_for",
	"custom_expected_joining",
	"custom_remarks",
)
ASKABLE = (PENDING, APPROVED)
REJECTABLE = (PENDING, CLARIFY)


def create(values: dict) -> str:
	"""Raise an MRF as the session employee: requested_by, company, JD and TAT are filled here; status
	Pending; HR Managers are told."""
	require_enabled("mrf")
	values = frappe._dict(frappe.parse_json(values) or {})
	employee = get_session_employee()
	if not policy.can_raise(frappe.session.user, values.department):
		frappe.throw(
			_("You cannot raise a manpower requisition for this department."), frappe.PermissionError
		)
	if cint(values.no_of_positions) < 1:
		frappe.throw(_("Number of Vacancies must be at least 1."))
	if values.custom_mrf_type == REPLACEMENT and not values.custom_replacement_for:
		# checked here: insert would fill the empty link with the user's own Employee (a user default)
		frappe.throw(_("Replacement For: choose the employee being replaced."))
	doc = frappe.new_doc(DOCTYPE)
	doc.update({field: values.get(field) for field in FIELDS})
	doc.update(
		{
			"no_of_positions": cint(values.no_of_positions),
			"custom_mrf_type": values.custom_mrf_type or policy.TYPES[0],
			"requested_by": employee,
			"company": frappe.db.get_value("Employee", employee, "company"),
			"status": PENDING,
			"posting_date": today(),
			"expected_by": values.custom_expected_joining or None,
			"expected_compensation": 0,  # HRMS requires it; the MRF form does not ask for it
		}
	)
	doc.insert(ignore_permissions=True)
	notify.submitted(doc)
	return doc.name


def on_validate(doc, method=None):
	"""doc_events validate (Desk and flow). Always: the replacement employee only on a Replacement; JD
	from the designation; HRMS's mandatory description from the JD; TAT category and days from the rules
	until the TAT due date is fixed at approval.

	While MRF is on: a new or Pending requisition needs its MRF type, work location and (Replacement) the
	employee replaced; the decision statuses are set only by this module's actions (flags.mrf_flow).
	While MRF is off, or on older requisitions, Job Requisition behaves as HRMS's."""
	if doc.custom_mrf_type != REPLACEMENT:
		doc.custom_replacement_for = None
	if cint(settings().get("mrf_enabled")):
		_check_mrf_fields(doc)
		_check_status_change(doc)
	if doc.designation and (not doc.custom_jd or doc.has_value_changed("designation")):
		doc.custom_jd = frappe.db.get_value("Designation", doc.designation, "description") or None
	if not doc.description:
		doc.description = doc.custom_jd or doc.designation
	if not doc.custom_tat_due:
		doc.custom_tat_category, doc.custom_tat_days = policy.tat_for(doc.designation)


def _check_mrf_fields(doc) -> None:
	if not (doc.is_new() or doc.status == PENDING):
		return
	if not doc.custom_mrf_type:
		frappe.throw(_("MRF Type is required."))
	if not doc.custom_work_location:
		frappe.throw(_("Work Location is required."))
	if doc.custom_mrf_type == REPLACEMENT and not doc.custom_replacement_for:
		frappe.throw(_("Replacement For: choose the employee being replaced."))


def _check_status_change(doc) -> None:
	"""Approve / Ask clarification / Reject set TAT due, decided by, the question and notify, so a
	decision status is never typed in. HRMS's own path stays open: a Job Opening closing marks its
	requisition Filled (not a decision status), and a Filled requisition may go back to Open & Approved
	(its TAT due date was fixed at the approval)."""
	if doc.flags.mrf_flow or not doc.has_value_changed("status") or doc.status not in DECISION_STATUSES:
		return
	before = doc.get_doc_before_save()
	if before and before.status == FILLED and doc.status == APPROVED:
		return
	frappe.throw(_("Use the MRF buttons (Approve / Ask clarification / Reject) to change the status."))


def _decidable(name: str):
	"""The requisition, locked, for an HR Manager's decision."""
	require_enabled("mrf")
	doc = frappe.get_doc(DOCTYPE, name, for_update=True)
	permissions.require_decider(doc)
	return doc


@frappe.whitelist(methods=["POST"])
def approve(name: str) -> None:
	doc = _decidable(name)
	if doc.status != PENDING:
		frappe.throw(_("Only a pending requisition can be approved."))
	doc.status = APPROVED
	doc.custom_decided_by = frappe.session.user
	doc.custom_reject_reason = None
	if not doc.custom_tat_due:
		doc.custom_tat_due = add_days(today(), cint(doc.custom_tat_days))
	doc.flags.mrf_flow = True
	doc.save(ignore_permissions=True)
	notify.approved(doc)


@frappe.whitelist(methods=["POST"])
def ask_clarification(name: str, question: str) -> None:
	doc = _decidable(name)
	question = (question or "").strip()
	if not question:
		frappe.throw(_("Please write the question."))
	if doc.status not in ASKABLE:
		frappe.throw(_("A clarification can be asked on a pending or approved requisition only."))
	doc.append(
		"custom_clarification",
		{"question": question, "asked_by": frappe.session.user, "asked_on": now_datetime()},
	)
	doc.status = CLARIFY
	doc.flags.mrf_flow = True
	doc.save(ignore_permissions=True)
	notify.clarification_asked(doc)


def answer(name: str, answer: str) -> None:
	"""The requester answers the open clarification; the requisition goes back to Pending."""
	require_enabled("mrf")
	doc = frappe.get_doc(DOCTYPE, name, for_update=True)
	if permissions.requester_user(doc) != frappe.session.user:
		frappe.throw(_("Only the requester can answer this clarification."), frappe.PermissionError)
	row = next((r for r in reversed(doc.custom_clarification) if not r.answer), None)
	if doc.status != CLARIFY or not row:
		frappe.throw(_("There is no clarification to answer."))
	answer = (answer or "").strip()
	if not answer:
		frappe.throw(_("Please write the answer."))
	row.answer = answer
	row.answered_on = now_datetime()
	doc.status = PENDING
	doc.flags.mrf_flow = True
	doc.save(ignore_permissions=True)
	notify.answered(doc)


@frappe.whitelist(methods=["POST"])
def reject(name: str, reason: str) -> None:
	doc = _decidable(name)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Please give a reason for rejecting."))
	if doc.status not in REJECTABLE:
		frappe.throw(_("Only a pending requisition can be rejected."))
	doc.status = REJECTED
	doc.custom_decided_by = frappe.session.user
	doc.custom_reject_reason = reason
	doc.flags.mrf_flow = True
	doc.save(ignore_permissions=True)
	doc.add_comment("Comment", reason)  # the approval progress shows it as the rejection remark
	notify.rejected(doc, reason)


def positions_filled(name: str) -> int:
	"""Employees who joined from a Job Applicant of one of the requisition's Job Openings, plus HR's
	manual count."""
	joined = 0
	openings = frappe.get_all("Job Opening", {"job_requisition": name}, pluck="name")
	applicants = openings and frappe.get_all("Job Applicant", {"job_title": ("in", openings)}, pluck="name")
	if applicants:
		joined = frappe.db.count("Employee", {"job_applicant": ("in", applicants)})
	return joined + cint(frappe.db.get_value(DOCTYPE, name, "custom_positions_filled"))


def days_left(doc) -> int | None:
	"""Days to the TAT due date of an approved requisition (negative: overdue); None otherwise."""
	if doc.get("status") != APPROVED or not doc.get("custom_tat_due"):
		return None
	return date_diff(getdate(doc.get("custom_tat_due")), getdate(today()))


def set_onload(doc, method=None):
	"""doc_events onload: what the Desk form's TAT banner and HR buttons need (public/js/job_requisition.js)."""
	if doc.is_new() or not cint(settings().get("mrf_enabled")):
		return
	decider = permissions.can_decide(doc)
	doc.set_onload(
		"mrf",
		{
			"can_decide": decider and doc.status == PENDING,
			"can_ask": decider and doc.status in ASKABLE,
			"can_reject": decider and doc.status in REJECTABLE,
			"positions_filled": positions_filled(doc.name),
			"days_left": days_left(doc),
		},
	)
