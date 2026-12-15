"""Resignation for the caller, in the app: the policy, submitting, the clarification answers, the
caller's own resignations and the documents HR issued.

The flow itself (review, recommendation, HR's decision, exit) is future.hr.resignation; this module
reads and writes only the caller's own. The dict an endpoint returns never carries the reporting
manager's or the HOD's user, recommendation or remark: the employee does not see them."""

import json
from functools import wraps

import frappe
from frappe import _
from frappe.utils import cint, get_datetime

from future.hr.resignation import exit as exit_flow
from future.hr.resignation import flow, notify
from future.hr.resignation import policy as rules
from future.mobile.connect.context import connect_api, current_employee
from future.mobile.utils.session import get_session_employee
from future.mobile.utils.dates import parse_date

DOCTYPE = "Resignation"
MAX_TEXT = 1000
STAGES = (
	"Submitted",
	"Under Review",
	"Pending Approval",
	"Approved",
	"Notice Period",
	"Exit Clearance",
	"Relieved",
)


def _caller() -> str:
	"""The caller's employee: the Active one, or else a Left one with a Relieved resignation, so that
	a relieved employee still sees the outcome and downloads the letters. Only policy, mine and
	document accept the second; every other endpoint keeps connect_api's Active-only guard."""
	active = get_session_employee(required=False)
	if active:
		return active
	relieved = frappe.get_all(
		DOCTYPE,
		filters={
			"status": "Relieved",
			"employee": ("in", _left_employees()),
		},
		pluck="employee",
		order_by="creation desc",
		limit=1,
	)
	if not relieved:
		frappe.throw(_("No employee linked to your login."), frappe.PermissionError)
	return relieved[0]


def _left_employees() -> list[str]:
	return frappe.get_all("Employee", {"user_id": frappe.session.user, "status": "Left"}, pluck="name") or [
		""
	]


def relieved_api(**whitelist_kwargs):
	"""frappe.whitelist() plus the _caller guard: a relieved employee passes as well as an active one."""

	def decorate(func):
		@wraps(func)
		def guarded(*args, **kwargs):
			_caller()
			return func(*args, **kwargs)

		return frappe.whitelist(**whitelist_kwargs)(guarded)

	return decorate


@relieved_api(methods=["GET"])
def policy() -> dict:
	"""{enabled, notice_days (the caller's own), open: the caller's open resignation or None}. A relieved
	employee can no longer resign: enabled is False for them."""
	employee = _caller()
	open_name = rules.open_resignation(employee)
	active = bool(get_session_employee(required=False))
	return {
		"enabled": active and bool(cint(rules.settings().resignation_enabled)),
		"notice_days": rules.notice_days_for(employee),
		"open": resignation_dict(open_name) if open_name else None,
	}


@connect_api(methods=["POST"])
def submit(resignation_date: str, proposed_lwd: str, reason: str, letter: str | None = None) -> dict:
	"""Resign: one open resignation per employee (the employee row is locked for the check and the
	insert, so two taps at once make one). `letter` is a file the caller uploaded."""
	employee = current_employee()
	if not cint(rules.settings().resignation_enabled):
		frappe.throw(_("Resignation is not open in the app. Please contact HR."))
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Please give a reason."))
	if len(reason) > MAX_TEXT:
		frappe.throw(_("Reason is too long."))
	letter = (letter or "").strip() or None
	if letter and not frappe.db.exists("File", {"file_url": letter, "owner": frappe.session.user}):
		frappe.throw(_("Please upload your letter again."))
	frappe.db.get_value("Employee", employee.name, "name", for_update=True)
	existing = rules.open_resignation(employee.name)
	if existing:
		frappe.throw(_("An open resignation already exists: {0}").format(existing))
	doc = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"employee": employee.name,
			"resignation_date": parse_date(resignation_date),
			"proposed_lwd": parse_date(proposed_lwd),
			"reason": reason,
			"resignation_letter": letter,
		}
	)
	doc.insert(ignore_permissions=True)  # the Employee role may read a resignation, not create one
	notify.notify(notify.hr_users(), _("{0} submitted a resignation.").format(doc.employee_name), doc)
	return resignation_dict(doc.name)


@connect_api(methods=["POST"])
def answer_clarification(name: str, row: str, answer: str) -> dict:
	"""The caller's answer to HR's question (the flow checks that the resignation is theirs)."""
	flow.answer_clarification(name, row, answer)
	return resignation_dict(name)


@relieved_api(methods=["GET"])
def mine() -> list[dict]:
	"""The caller's own resignations, newest first."""
	names = frappe.get_all(
		DOCTYPE,
		filters={"employee": _caller()},
		pluck="name",
		order_by="creation desc, name desc",
	)
	return [resignation_dict(n) for n in names]


@relieved_api(methods=["GET"])
def document(name: str, kind: str) -> None:
	"""The relieving letter or experience certificate HR issued, as a PDF download. Only the
	resignation's own employee, only once relieved and only once issued."""
	employee = _caller()
	row = frappe.db.get_value(
		DOCTYPE, name, ["employee", "status", *exit_flow.ISSUED_FLAGS.values()], as_dict=True
	)
	flag = exit_flow.ISSUED_FLAGS.get(kind)
	if not row or row.employee != employee or row.status != "Relieved" or not flag or not cint(row.get(flag)):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	label = exit_flow.PRINT_FORMATS[kind]
	doc = frappe.get_doc(DOCTYPE, name)
	doc.flags.ignore_permissions = True  # the employee may read, not print: this is HR's issued copy
	frappe.local.response.filename = f"{label}.pdf"
	frappe.local.response.filecontent = frappe.get_print(
		DOCTYPE, name, print_format=label, doc=doc, as_pdf=True
	)
	frappe.local.response.type = "download"


# the dict


def resignation_dict(name: str) -> dict:
	"""One of the caller's resignations, as the app shows it."""
	doc = frappe.get_doc(DOCTYPE, name)
	return {
		"name": doc.name,
		"status": doc.status,
		"resignation_date": str(doc.resignation_date),
		"proposed_lwd": str(doc.proposed_lwd),
		"reason": doc.reason,
		"letter": doc.resignation_letter,
		"notice_days": doc.notice_days,
		"lwd": str(doc.lwd) if doc.lwd else None,
		"notice_waived": bool(cint(doc.notice_waived)),
		"hr_remark": doc.hr_remark,
		"stages": stages(doc),
		"clarifications": [
			{
				"row": c.name,
				"question": c.question,
				"asked_at": _stamp(c.asked_at),
				"answer": c.answer,
				"answered_at": _stamp(c.answered_at),
			}
			for c in doc.clarifications
		],
		"clearance": [
			{"activity": t["activity"], "owner": _task_owner(t), "status": t["status"]}
			for t in exit_flow._tasks(doc)
		],
		"fnf_status": exit_flow.fnf_status_of(doc),
		"documents": [
			{"kind": kind, "label": label, "issued": bool(cint(doc.get(exit_flow.ISSUED_FLAGS[kind])))}
			for kind, label in exit_flow.PRINT_FORMATS.items()
		],
	}


def stages(doc) -> list[dict]:
	"""The seven stages with where the resignation is; a rejected one ends at "Rejected" after the
	stages it went through. A stage the resignation passed by without stopping is "skipped": Notice
	Period when the notice was waived (or clearance started from Approved), Pending Approval when HR
	decided straight from Under Review. `at` is when the status was first reached (from the saved
	versions; none where frappe saved no version)."""
	reached = _reached(doc)
	if doc.status == "Rejected":
		done = ["Submitted", "Under Review"]
		if _reached_pending_approval(doc, reached):
			done.append("Pending Approval")
		return [{"status": s, "state": "done", "at": reached.get(s)} for s in done] + [
			{"status": "Rejected", "state": "current", "at": reached.get("Rejected")}
		]
	current = STAGES.index(doc.status) if doc.status in STAGES else 0
	skipped = set()
	if current > STAGES.index("Pending Approval") and not _reached_pending_approval(doc, reached):
		skipped.add("Pending Approval")
	if current > STAGES.index("Notice Period") and (
		cint(doc.notice_waived) or ("Exit Clearance" in reached and "Notice Period" not in reached)
	):
		skipped.add("Notice Period")

	def state(i, s):
		if i == current:
			return "current"
		if i > current:
			return "todo"
		return "skipped" if s in skipped else "done"

	return [
		{"status": s, "state": state(i, s), "at": None if s in skipped else reached.get(s)}
		for i, s in enumerate(STAGES)
	]


def _reached_pending_approval(doc, reached: dict) -> bool:
	"""Pending Approval is reached once no recommendation is left Pending after sending for one."""
	if "Pending Approval" in reached:
		return True
	return bool(cint(doc.sent_for_recommendation)) and "Pending" not in (
		doc.rm_recommendation,
		doc.hod_recommendation,
	)


def _reached(doc) -> dict[str, str]:
	"""{status: when it was first reached}; Submitted is the creation."""
	reached = {"Submitted": _stamp(doc.creation)}
	versions = frappe.get_all(
		"Version",
		# a deleted resignation's name can come back (naming series revert): not its old versions
		filters={"ref_doctype": DOCTYPE, "docname": doc.name, "creation": (">=", doc.creation)},
		fields=["creation", "data"],
		order_by="creation asc",
	)
	for v in versions:
		try:
			changed = json.loads(v.data or "{}").get("changed") or []
		except ValueError:
			continue
		for change in changed:
			if len(change) == 3 and change[0] == "status" and change[2]:
				reached.setdefault(change[2], _stamp(v.creation))
	return reached


def _stamp(value) -> str | None:
	return get_datetime(value).strftime("%Y-%m-%d %H:%M:%S") if value else None


def _task_owner(task: dict) -> str | None:
	if task.get("user"):
		return frappe.db.get_value("User", task["user"], "full_name") or task["user"]
	return task.get("role")
