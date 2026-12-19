"""The MRF flow on HRMS Job Requisition.

A Pending requisition is at a stage (custom_stage, future.hr.mrf.permissions):
1. Verification: a verifier role holder Verifies (-> Director Approval: verified by / on recorded, the
   director resolved and stored; with Director approval off in Future HR Settings, Verify approves).
   A requisition raised by a verifier role holder starts at Director Approval.
2. Director Approval: the director Approves ("Open & Approved"; the TAT clock starts once, at the first
   approval).
At either stage whoever acts there may Ask clarification ("Clarification Requested"; the requester
answers -> Pending at the stage it was asked in) or Reject (reason required). `approve` is the current
stage's action (Verify at Verification), as app builds that know no stages call it. An approved
requisition can still be asked about; its TAT due date stays the one fixed at the first approval,
whatever happens to the TAT rules later.

Every entry point refuses with 403 "Not enabled" while MRF is switched off. Writes go through here with
ignore_permissions after this module's own checks (future.hr.mrf.permissions)."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, get_datetime, getdate, now_datetime, today

from future.hr.mrf import notify, permissions, policy
from future.hr.mrf.permissions import DIRECTOR, VERIFICATION
from future.hr.performance.policy import require_enabled, settings
from future.mobile.utils.session import get_session_employee

DOCTYPE = "Job Requisition"
PENDING = "Pending"
APPROVED = "Open & Approved"
CLARIFY = "Clarification Requested"
REJECTED = "Rejected"
REPLACEMENT = "Replacement"
FILLED = "Filled"
# set only by the flow's actions (Pending too, once a requisition has left it)
DECISION_STATUSES = (APPROVED, CLARIFY, REJECTED)
# set only by the flow
STAGE_FIELDS = ("custom_stage", "custom_verified_by", "custom_verified_on", "custom_director")
REASON_REQUIRED = "Reason for Recruitment is required."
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
	Pending at its first stage (on_validate); whoever acts there is told."""
	require_enabled("mrf")
	values = frappe._dict(frappe.parse_json(values) or {})
	employee = get_session_employee()
	if not policy.can_raise(frappe.session.user, values.department):
		frappe.throw(
			_("You cannot raise a manpower requisition for this department."), frappe.PermissionError
		)
	if cint(values.no_of_positions) < 1:
		frappe.throw(_("Number of Vacancies must be at least 1."))
	if not (values.reason_for_requesting or "").strip():
		frappe.throw(_(REASON_REQUIRED))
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

	The stage, verified by / on and director are set only by this module (flags.mrf_flow); a new
	requisition starts with none, and, while MRF is on and it is Pending, at its first stage.

	While MRF is on: a new or Pending requisition needs its MRF type, work location, (Replacement) the
	employee replaced and a reason; the decision statuses are set only by this module's actions.
	While MRF is off, or on older requisitions, Job Requisition behaves as HRMS's."""
	if doc.custom_mrf_type != REPLACEMENT:
		doc.custom_replacement_for = None
	enabled = cint(settings().get("mrf_enabled"))
	_check_stage_fields(doc)
	if enabled:
		_check_mrf_fields(doc)
		_check_status_change(doc)
	if doc.is_new() and not doc.flags.mrf_flow:
		_start(doc, enabled)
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
	if not (doc.reason_for_requesting or "").strip():
		frappe.throw(_(REASON_REQUIRED))


def _start(doc, enabled) -> None:
	"""A new requisition's first stage: Director Approval when its requester holds the verifier role
	(they cannot verify their own) and Director approval is on, else Verification."""
	for field in STAGE_FIELDS:
		doc.set(field, None)
	if not enabled or doc.status != PENDING:
		return
	requester = permissions.requester_user(doc)
	if requester and permissions.is_verifier(requester) and _director_on():
		_enter_director(doc)
	else:
		doc.custom_stage = VERIFICATION


def _director_on() -> bool:
	return bool(cint(settings().get("mrf_director_approval")))


def _enter_director(doc) -> None:
	"""Director Approval, with the director resolved now (again on every entry)."""
	doc.custom_stage = DIRECTOR
	doc.custom_director = policy.director_for(doc.department, doc.requested_by)


def _same(old, new, fieldtype: str) -> bool:
	if fieldtype == "Datetime":
		return (get_datetime(old) if old else None) == (get_datetime(new) if new else None)
	return (old or "") == (new or "")


def _check_stage_fields(doc) -> None:
	"""Stage, verified by / on and director change only through Verify / Approve / the clarification."""
	if doc.flags.mrf_flow or doc.is_new():
		return
	before = doc.get_doc_before_save()
	if not before:
		return
	for field in STAGE_FIELDS:
		fieldtype = "Datetime" if field == "custom_verified_on" else "Data"
		if not _same(before.get(field), doc.get(field), fieldtype):
			frappe.throw(_("Use the MRF buttons (Verify / Approve) to move a requisition to its next stage."))


def _check_status_change(doc) -> None:
	"""Approve / Ask clarification / Reject set TAT due, decided by, the question and notify, so a
	decision status is never typed in. HRMS's own path stays open: a Job Opening closing marks its
	requisition Filled (not a decision status), and a Filled requisition may go back to Open & Approved
	(its TAT due date was fixed at the approval)."""
	if doc.flags.mrf_flow or not doc.has_value_changed("status"):
		return
	before = doc.get_doc_before_save()
	# Pending is where a requisition starts; back to it only through an answered clarification
	if doc.status not in DECISION_STATUSES and not (doc.status == PENDING and before):
		return
	if before and before.status == FILLED and doc.status == APPROVED:
		return
	frappe.throw(
		_("Use the MRF buttons (Verify / Approve / Ask clarification / Reject) to change the status.")
	)


def _decidable(name: str):
	"""The requisition, locked, for whoever acts at its stage."""
	require_enabled("mrf")
	doc = frappe.get_doc(DOCTYPE, name, for_update=True)
	permissions.require_actor(doc)
	return doc


@frappe.whitelist(methods=["POST"])
def verify(name: str) -> None:
	"""Verification: on to Director Approval (the director is told), or approved when Director approval
	is off."""
	require_enabled("mrf")
	doc = frappe.get_doc(DOCTYPE, name, for_update=True)
	if permissions.requester_user(doc) == frappe.session.user:
		frappe.throw(_("You cannot decide your own request."), frappe.PermissionError)
	if not permissions.is_verifier():
		frappe.throw(
			_("Only a {0} can verify a manpower requisition.").format(_(policy.verifier_role())),
			frappe.PermissionError,
		)
	_verify(doc)


def _verify(doc) -> None:
	if doc.status != PENDING or permissions.stage(doc) != VERIFICATION:
		frappe.throw(_("Only a pending requisition waiting for verification can be verified."))
	doc.custom_verified_by = frappe.session.user
	doc.custom_verified_on = now_datetime()
	if not _director_on():
		_approve(doc)
		return
	_enter_director(doc)
	doc.flags.mrf_flow = True
	doc.save(ignore_permissions=True)
	notify.verified(doc)


@frappe.whitelist(methods=["POST"])
def approve(name: str) -> None:
	"""The current stage's action: Verify at Verification, Approve at Director Approval."""
	doc = _decidable(name)
	if permissions.stage(doc) == VERIFICATION:
		_verify(doc)
		return
	if doc.status != PENDING:
		frappe.throw(_("Only a pending requisition can be approved."))
	_approve(doc)


def _approve(doc) -> None:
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
		{
			"question": question,
			"asked_by": frappe.session.user,
			"asked_on": now_datetime(),
			"stage": permissions.stage(doc),
		},
	)
	doc.status = CLARIFY
	doc.flags.mrf_flow = True
	doc.save(ignore_permissions=True)
	notify.clarification_asked(doc)


def answer(name: str, answer: str) -> None:
	"""The requester answers the open clarification; the requisition goes back to Pending at the stage
	the question was asked in (Verification for one asked before stages existed; the director resolved
	again)."""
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
	if row.stage == DIRECTOR:
		_enter_director(doc)
	else:
		doc.custom_stage = VERIFICATION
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


def _waiting_for_director(doc) -> bool:
	return bool(doc) and doc.get("status") == PENDING and permissions.stage(doc) == DIRECTOR


def on_update(doc, method=None):
	"""doc_events on_update: a requisition waiting at Director Approval is shared (read, write) with its
	director(s), so that a director without HRMS's Job Requisition roles opens it in Desk and decides it
	in the app (whose checks include frappe's write permission); once it leaves the stage the share is
	read only."""
	before = doc.get_doc_before_save()
	now = _waiting_for_director(doc)
	if now and not (
		_waiting_for_director(before) and (before.custom_director or "") == (doc.custom_director or "")
	):
		for user in permissions.director_users(doc):
			frappe.share.add_docshare(
				DOCTYPE, doc.name, user, read=1, write=1, flags={"ignore_share_permission": True}
			)
	if _waiting_for_director(before) and not (
		now and (before.custom_director or "") == (doc.custom_director or "")
	):
		keep = set(permissions.director_users(doc)) if now else set()
		for user in permissions.director_users(before):
			if user not in keep and frappe.share.get_share_name(DOCTYPE, doc.name, user, 0):
				frappe.share.set_docshare_permission(
					DOCTYPE, doc.name, user, "write", 0, flags={"ignore_share_permission": True}
				)


def set_onload(doc, method=None):
	"""doc_events onload: what the Desk form's banner and MRF buttons need (public/js/job_requisition.js)."""
	if doc.is_new() or not cint(settings().get("mrf_enabled")):
		return
	actor = permissions.is_stage_actor(doc)
	stage = permissions.stage(doc)
	waiting = doc.status in (PENDING, CLARIFY)
	if stage == DIRECTOR:
		acts = frappe.utils.get_fullname(doc.custom_director) if doc.custom_director else _("Management")
	else:
		acts = _(policy.verifier_role())
	doc.set_onload(
		"mrf",
		{
			"can_decide": permissions.can_decide(doc),
			"can_verify": permissions.can_verify(doc),
			"can_approve": permissions.can_approve(doc),
			"verify_approves": not _director_on(),
			"can_ask": actor and doc.status in ASKABLE,
			"can_reject": actor and doc.status in REJECTABLE,
			"stage": stage if waiting else None,
			"waiting_for": acts if waiting else None,
			"verified_by": frappe.utils.get_fullname(doc.custom_verified_by)
			if doc.custom_verified_by
			else None,
			"positions_filled": positions_filled(doc.name),
			"days_left": days_left(doc),
		},
	)
