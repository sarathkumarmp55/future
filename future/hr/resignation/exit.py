"""Notice period, exit clearance, Full and Final and relieving of a Resignation.

Same conventions as flow.py: load under a row lock, check the role, save with ignore_permissions, leave
a timeline comment, tell the employee in short plain English (never an RM/HOD remark)."""

import frappe
from frappe import _
from frappe.utils import cint, date_diff, getdate, nowdate

from future.hr.resignation import flow, policy

PRINT_FORMATS = {
	"relieving_letter": "Relieving Letter",
	"experience_certificate": "Experience Certificate",
}
ISSUED_FLAGS = {
	"relieving_letter": "relieving_letter_issued",
	"experience_certificate": "experience_certificate_issued",
}
OPEN_FOR_FNF = ("Exit Clearance", "Notice Period", "Approved")
TASK_DONE = ("Completed", "Cancelled")
SAVEPOINT = "resignation_daily"


# scheduler


def daily(today=None) -> None:
	"""Approved the day before or earlier -> Notice Period; inside the clearance window -> Exit Clearance."""
	previous = frappe.session.user
	frappe.set_user("Administrator")
	try:
		day = getdate(today or nowdate())
		for name in _approved_names(day):
			_guarded(_to_notice, name)
		window = cint(policy.settings().get("resignation_clearance_days_before_lwd"))
		for name in frappe.get_all(
			"Resignation", {"status": "Notice Period", "lwd": ("is", "set")}, ["name", "lwd"], as_list=True
		):
			if date_diff(getdate(name[1]), day) <= window:
				_guarded(_start, name[0])
	finally:
		frappe.set_user(previous)


def _approved_names(day) -> list[str]:
	rows = frappe.get_all("Resignation", {"status": "Approved"}, ["name", "decided_at"], as_list=True)
	return [n for n, decided in rows if decided and getdate(decided) < day]


def _guarded(fn, name: str) -> None:
	"""One broken resignation never stops the rest."""
	frappe.db.savepoint(SAVEPOINT)
	try:
		fn(name)
		frappe.db.commit()  # a later deadlock then loses at most the current item
	except Exception:  # noqa: BLE001 - logged below, the loop goes on
		try:
			frappe.db.rollback(save_point=SAVEPOINT)
		except Exception:  # noqa: BLE001 - a deadlock already ended the transaction and its savepoint
			frappe.db.rollback()
		frappe.log_error(
			title=f"Resignation: daily step failed for {name}",
			reference_doctype="Resignation",
			reference_name=name,
		)


def _to_notice(name: str) -> None:
	doc = flow._load(name)
	if doc.status != "Approved":
		return
	doc.status = "Notice Period"
	flow._save(doc, _("Notice period started."))


def _start(name: str) -> None:
	doc = flow._load(name)
	if doc.status in ("Approved", "Notice Period"):
		_begin_clearance(doc)


# clearance


@frappe.whitelist()
def start_clearance(name: str) -> dict:
	"""Approved or Notice Period -> Exit Clearance. Also runs again in Exit Clearance when the linked
	separation was cancelled outside the flow and no newer one replaced it: it links or makes a new one."""
	flow._require_hr()
	doc = flow._load(name)
	flow._require_not_own(doc)
	if doc.status == "Exit Clearance" and needs_new_separation(doc):
		return _begin_clearance(doc, restart=True)
	return _begin_clearance(doc)


def _begin_clearance(doc, restart: bool = False) -> dict:
	"""Approved or Notice Period -> Exit Clearance: the separation (linked or new), the exit interview."""
	if not restart:
		flow._require_status(doc, "Approved", "Notice Period")
	separation, created_empty = _separation_for(doc)
	doc.employee_separation = separation
	doc.exit_interview = _exit_interview_for(doc)
	doc.status = "Exit Clearance"
	if not restart:
		doc.flags.notify = (
			[flow._employee_user(doc)],
			_("Your exit clearance has started. Please complete your handover."),
		)
	out = flow._run(doc, _("Exit clearance restarted.") if restart else _("Exit clearance started."))
	if created_empty:
		out["message"] = _("Add clearance activities to {0}").format(separation)
	return out


def _since(doc) -> dict:
	"""Filters for the employee's records made for this resignation: never one from an earlier exit."""
	return {"employee": doc.employee, "docstatus": ("!=", 2), "creation": (">=", doc.creation)}


def _newest(doctype: str, doc) -> str | None:
	rows = frappe.get_all(doctype, _since(doc), pluck="name", order_by="creation desc", limit=1)
	return rows[0] if rows else None


def live_separation(doc) -> str | None:
	"""The linked separation; when HR cancelled it, the newest one made for this resignation instead
	(relinked), or None. With None in Exit Clearance, start_clearance runs again to make a new one."""
	linked = doc.employee_separation
	if not linked or frappe.db.get_value("Employee Separation", linked, "docstatus") != 2:
		return linked
	newer = _newest("Employee Separation", doc)
	if newer:
		doc.employee_separation = newer
		frappe.db.set_value("Resignation", doc.name, "employee_separation", newer, update_modified=False)
	return newer


def needs_new_separation(doc) -> bool:
	return doc.status == "Exit Clearance" and not live_separation(doc)


def _separation_for(doc) -> tuple[str, bool]:
	"""(separation name, True when it was created with no template activities)."""
	existing = _newest("Employee Separation", doc)
	if existing:
		return existing, False
	template = policy.settings().get("resignation_separation_template")
	employee = frappe.db.get_value(
		"Employee", doc.employee, ["company", "department", "designation"], as_dict=True
	)
	sep = frappe.new_doc("Employee Separation")
	sep.update(
		{
			"employee": doc.employee,
			"company": employee.company,
			"department": employee.department,
			"designation": employee.designation,
			"resignation_letter_date": doc.resignation_date,
			# HRMS starts each task on boarding_begins_on + begin_on: clearance starts today
			"boarding_begins_on": nowdate(),
		}
	)
	activities = []
	if template:
		sep.employee_separation_template = template
		for row in frappe.get_doc("Employee Separation Template", template).activities:
			activities.append(
				{
					f: row.get(f)
					for f in (
						"activity_name",
						"user",
						"role",
						"task_weight",
						"description",
						"duration",
						"begin_on",
						"required_for_employee_creation",
					)
				}
			)
		sep.set("activities", activities)
	sep.insert(ignore_permissions=True)
	sep.submit()
	return sep.name, not activities


def _exit_interview_for(doc) -> str | None:
	"""The exit interview made for this resignation, or a new one. HRMS allows one open interview per
	employee: while one from an earlier exit is still there, none is linked or made (HR cancels the
	old one; the relieve warnings say the interview is not submitted)."""
	existing = _newest("Exit Interview", doc)
	if existing:
		return existing
	if frappe.db.exists("Exit Interview", {"employee": doc.employee, "docstatus": ("!=", 2)}):
		return None
	if not frappe.db.get_value("Employee", doc.employee, "relieving_date"):
		frappe.db.set_value("Employee", doc.employee, "relieving_date", doc.lwd)  # the interview needs it
	interview = frappe.get_doc(
		{
			"doctype": "Exit Interview",
			"employee": doc.employee,
			"company": frappe.db.get_value("Employee", doc.employee, "company"),
			"date": doc.lwd,
			"status": "Pending",
		}
	)
	interview.insert(ignore_permissions=True)
	return interview.name


def _tasks(doc) -> list[dict]:
	separation = live_separation(doc)
	if not separation:
		return []
	rows = frappe.get_all(
		"Employee Boarding Activity",
		filters={"parent": separation, "parenttype": "Employee Separation"},
		fields=["activity_name", "user", "role", "task"],
		order_by="idx asc",
	)
	task_status = {}
	tasks = [r.task for r in rows if r.task]
	if tasks:
		task_status = dict(frappe.get_all("Task", {"name": ("in", tasks)}, ["name", "status"], as_list=True))
	return [
		{
			"activity": r.activity_name,
			"user": r.user,
			"role": r.role,
			"task": r.task,
			# no task yet counts as open
			"status": task_status.get(r.task) or "Open",
		}
		for r in rows
	]


@frappe.whitelist()
def clearance_tasks(name: str) -> list[dict]:
	flow._require_hr()
	return _tasks(frappe.get_doc("Resignation", name))


# Full and Final


@frappe.whitelist()
def create_fnf(name: str) -> dict:
	"""An unsaved Full and Final Statement for the form to open; sync_fnf links it when HR saves it."""
	flow._require_hr()
	doc = frappe.get_doc("Resignation", name)
	if doc.status not in ("Approved", "Notice Period", "Exit Clearance", "Relieved") or not doc.lwd:
		frappe.throw(_("Full & Final can be created after approval."))
	fnf = frappe.new_doc("Full and Final Statement")
	fnf.employee = doc.employee
	fnf.company = doc.company
	fnf.transaction_date = doc.lwd
	out = fnf.as_dict()
	out["__islocal"] = 1
	return out


def fnf_status_of(doc) -> str | None:
	"""The linked statement's state, read live: HRMS sets Paid or Cancelled with db_set, which fires no event."""
	if not doc.full_and_final_statement:
		return None
	row = frappe.db.get_value(
		"Full and Final Statement", doc.full_and_final_statement, ["docstatus", "status"], as_dict=True
	)
	if not row:
		return None
	if row.docstatus == 0:
		return "Draft"
	if row.docstatus == 2:
		return "Cancelled"
	return row.status


def sync_fnf(doc, method=None) -> None:
	"""Doc event of Full and Final Statement: link it to the employee's newest resignation, if that is open or relieved and not linked elsewhere."""
	if not doc.employee:
		return
	# only the newest resignation counts: an older one (a rehire's first exit) is never touched
	row = frappe.get_all(
		"Resignation",
		{"employee": doc.employee},
		["name", "status", "full_and_final_statement"],
		order_by="creation desc",
		limit=1,
	)
	if not row:
		return
	row = row[0]
	if row.status not in (*OPEN_FOR_FNF, "Relieved"):
		return
	if row.full_and_final_statement and row.full_and_final_statement != doc.name:
		return
	if doc.docstatus == 2 and not row.full_and_final_statement:
		return  # a cancelled statement that was never linked links nothing
	state = {0: "Draft", 2: "Cancelled"}.get(doc.docstatus, doc.status)
	frappe.db.set_value(
		"Resignation",
		row.name,
		{"full_and_final_statement": doc.name, "fnf_status": state},
		update_modified=False,
	)


# relieving


@frappe.whitelist()
def mark_relieved(name: str) -> dict:
	flow._require_manager()
	doc = flow._load(name)
	flow._require_not_own(doc)
	flow._require_status(doc, "Exit Clearance")
	if not doc.lwd or getdate(nowdate()) < getdate(doc.lwd):
		frappe.throw(_("The employee cannot be relieved before the last working day."))
	if needs_new_separation(doc):
		frappe.throw(_("The Employee Separation was cancelled. Start Exit Clearance again."))
	open_tasks = [t["activity"] for t in _tasks(doc) if t["status"] not in TASK_DONE]
	if open_tasks:
		frappe.throw(_("Clearance is not complete: {0}.").format(", ".join(open_tasks)))
	warnings = relieve_warnings(doc)
	# through the document, so ERPNext's own checks run (for example people still reporting to them)
	employee = frappe.get_doc("Employee", doc.employee)
	employee.status = "Left"
	employee.relieving_date = doc.lwd
	employee.save(ignore_permissions=True)
	doc.status = "Relieved"
	doc.flags.notify = (
		[flow._employee_user(doc)],
		_("You have been relieved from service. Thank you for your contribution."),
	)
	out = flow._run(doc, _("Relieved."))
	out["warnings"] = warnings
	return out


def relieve_warnings(doc) -> list[str]:
	warnings = []
	if not _tasks(doc):
		warnings.append(_("No clearance activities were recorded for this employee."))
	fnf = (
		frappe.db.get_value(
			"Full and Final Statement", doc.full_and_final_statement, ["docstatus", "status"], as_dict=True
		)
		if doc.full_and_final_statement
		else None
	)
	if not fnf or fnf.docstatus == 2:
		warnings.append(_("Full and Final Statement is not made."))
	elif fnf.docstatus == 0 or fnf.status != "Paid":
		warnings.append(_("Full and Final Statement is not paid."))
	if not doc.exit_interview or frappe.db.get_value("Exit Interview", doc.exit_interview, "docstatus") != 1:
		warnings.append(_("Exit interview is not submitted."))
	return warnings


@frappe.whitelist()
def issue_document(name: str, kind: str) -> dict:
	flow._require_manager()
	if kind not in PRINT_FORMATS:
		frappe.throw(_("Unknown document: {0}").format(kind))
	doc = flow._load(name)
	flow._require_status(doc, "Relieved")
	doc.set(ISSUED_FLAGS[kind], 1)
	doc.flags.notify = (
		[flow._employee_user(doc)],
		_("Your {0} is ready.").format(_(PRINT_FORMATS[kind]).lower()),
	)
	return flow._run(doc, _("{0} issued.").format(_(PRINT_FORMATS[kind])))
