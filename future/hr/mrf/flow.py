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
ON_HOLD = "On Hold"
# waiting for a decision or an answer: its status moves only through the flow
WAITING = (PENDING, "Clarification Requested")
# set only by the flow
STAGE_FIELDS = ("custom_stage", "custom_verified_by", "custom_verified_on", "custom_director")
# set only by the flow too: an approval's own marks (Filled and back need them)
DECISION_FIELDS = ("custom_decided_by", "custom_tat_due", "custom_was_approved")
# fixed once raised (while MRF is on): who raised it and for which department decide who acts on it
RAISED_FIELDS = ("requested_by", "department")
FIELD_TYPES = {"custom_verified_on": "Datetime", "custom_tat_due": "Date", "custom_was_approved": "Check"}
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
	skipped = enabled and _skip_unapproved_fill(doc)
	_check_stage_fields(doc, enabled)
	if enabled and not skipped:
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
	# required when raised and on a user's save; the flow's saves (Verify, Approve...) of a requisition
	# raised before the reason was required let it through
	if doc.flags.mrf_flow and not doc.is_new():
		return
	if not (doc.reason_for_requesting or "").strip():
		frappe.throw(_(REASON_REQUIRED))


def _start(doc, enabled) -> None:
	"""A new requisition's first stage: Director Approval when its requester holds the verifier role
	(they cannot verify their own) and Director approval is on, else Verification. Whatever an insert
	(REST, Data Import) gave for the stage or decision fields is dropped while MRF is on: only the flow
	sets them. While it is off, Job Requisition is HRMS's and an insert keeps what it gave."""
	if not enabled:
		return
	for field in STAGE_FIELDS + DECISION_FIELDS:
		doc.set(field, 0 if field == "custom_was_approved" else None)
	if doc.status != PENDING:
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
	if fieldtype == "Check":
		return cint(old) == cint(new)
	if fieldtype == "Date":
		return (getdate(old) if old else None) == (getdate(new) if new else None)
	return (old or "") == (new or "")


def _changed(doc, before, fields) -> bool:
	return any(not _same(before.get(f), doc.get(f), FIELD_TYPES.get(f, "Data")) for f in fields)


def _check_stage_fields(doc, enabled) -> None:
	"""Stage, verified by / on, director, decided by and TAT due change only through the MRF actions;
	while MRF is on, requested_by and department are fixed once raised."""
	if doc.flags.mrf_flow or doc.is_new():
		return
	before = doc.get_doc_before_save()
	if not before:
		return
	if _changed(doc, before, STAGE_FIELDS + DECISION_FIELDS):
		frappe.throw(_("Use the MRF buttons (Verify / Approve) to move a requisition to its next stage."))
	if enabled and _changed(doc, before, RAISED_FIELDS):
		frappe.throw(_("Requested By and Department cannot be changed once an MRF is raised."))


def _approved(doc) -> bool:
	"""Approved at some time: custom_was_approved (flow-only) is set by the approval, and once by the
	patch mrf_mark_legacy_approved for requisitions HR approved under plain HRMS (no TAT due: filling one
	would send them past-TAT alerts); the TAT due date is fixed only at an approval too."""
	return bool(doc and (cint(doc.get("custom_was_approved")) or doc.get("custom_tat_due")))


def _skip_unapproved_fill(doc) -> bool:
	"""HRMS's Job Opening close (job_opening.update_job_requisition_status: get_doc, status "Filled",
	ignore_mandatory, save; also run by the daily close of expired openings) on a requisition never
	approved: the requisition keeps its status and the opening still closes. A refusal here would fail
	the Job Opening save, and the daily job for every later opening."""
	before = doc.get_doc_before_save()
	if (
		doc.flags.mrf_flow
		or not doc.flags.ignore_mandatory
		or not before
		or doc.status != FILLED
		or before.status == FILLED
		or _approved(before)
	):
		return False
	doc.status = before.status
	doc.completed_on = before.completed_on
	frappe.msgprint(
		_("Manpower requisition {0} is not approved, so it was not marked Filled.").format(doc.name),
		alert=True,
	)
	return True


def _check_status_change(doc) -> None:
	"""Verify / Approve / Ask clarification / Reject set the stage, TAT due, decided by, the question and
	notify, so a status is never typed in on the way: a new requisition starts Pending, and one waiting
	(Pending, Clarification Requested) moves only through the flow. After the decision HRMS's own
	statuses stay open: an approved requisition (_approved) may be Filled (a Job
	Opening closing does it), put On Hold or Cancelled and go back to Open & Approved; a rejected one
	may be Cancelled or put On Hold."""
	if doc.flags.mrf_flow or not doc.has_value_changed("status"):
		return
	before = doc.get_doc_before_save()
	if not before:
		allowed = doc.status == PENDING
	else:
		# decided: On Hold / Cancelled freely; Open & Approved / Filled only once approved
		allowed = (
			before.status not in WAITING
			and doc.status not in (*WAITING, REJECTED)
			and (doc.status not in (APPROVED, FILLED) or _approved(before))
		)
	if allowed:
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
	if permissions.is_own(doc):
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
	doc.custom_was_approved = 1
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
	if row.stage == DIRECTOR and _director_on():
		_enter_director(doc)
	else:
		# asked at Verification, or Director approval switched off since: the verifier's Verify
		# decides (never the requester's answer)
		doc.custom_stage = VERIFICATION
		doc.custom_director = None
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
	# an earlier approval no longer counts (_approved): Rejected, or On Hold after it, is never
	# Open & Approved or Filled by hand
	doc.custom_was_approved = 0
	doc.custom_tat_due = None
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
	in the app (whose checks include frappe's write permission; frappe's has_permission hooks can only
	deny). Once it leaves the stage its stored director keeps a read-only share; everyone else's share
	made here goes, as does a replaced director's. The shares made here are the requisition's write
	shares and the stored director's."""
	before = doc.get_doc_before_save()
	keys = ("status", "custom_stage", "custom_director")
	if before and all((before.get(k) or "") == (doc.get(k) or "") for k in keys):
		return
	flags = {"ignore_share_permission": True}
	waiting = _waiting_for_director(doc)
	writers = set(permissions.director_users(doc)) if waiting else set()
	reader = None if waiting else doc.custom_director
	ours = set(
		frappe.get_all(
			"DocShare",
			filters={"share_doctype": DOCTYPE, "share_name": doc.name, "write": 1, "everyone": 0},
			pluck="user",
		)
	)
	if before and before.custom_director:
		ours.add(before.custom_director)
	for user in ours - writers - {reader}:
		share = frappe.share.get_share_name(DOCTYPE, doc.name, user, 0)
		if share:
			frappe.delete_doc("DocShare", share, ignore_permissions=True, flags=flags)
	for user in writers:
		frappe.share.add_docshare(DOCTYPE, doc.name, user, read=1, write=1, flags=flags)
	if reader and frappe.share.get_share_name(DOCTYPE, doc.name, reader, 0):
		frappe.share.set_docshare_permission(DOCTYPE, doc.name, reader, "write", 0, flags=flags)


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
