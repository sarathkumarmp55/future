"""Shift Requests of the session employee: what can be requested, and creating a request (its list,
detail and timeline are the `requests` endpoints, kind "shift")."""

import frappe
from frappe import _

from future.mobile.kinds import get_kind
from future.mobile.kinds.base import user_ref
from future.mobile.kinds.shift import current_shift, free_rejected_dates, hhmm
from future.mobile.utils.approvers import default_shift_approver
from future.mobile.utils.dates import parse_date
from future.mobile.utils.session import get_session_employee, run_locked


@frappe.whitelist(methods=["GET"])
def request_options() -> dict:
	"""{"shift_types": [{name, start, end}], "approver": {user, full_name} | None,
	"current_shift": {name, start, end} | None}. The types are every Shift Type but the employee's
	default shift (HRMS refuses a request for it), by start time; the approver is who a new request
	goes to."""
	employee = get_session_employee()
	default_shift = frappe.db.get_value("Employee", employee, "default_shift")
	filters = {"name": ("!=", default_shift)} if default_shift else {}
	types = frappe.get_all(
		"Shift Type",
		filters=filters,
		fields=["name", "start_time", "end_time"],
		order_by="start_time asc, name asc",
	)
	return {
		"shift_types": [
			{"name": t.name, "start": hhmm(t.start_time), "end": hhmm(t.end_time)} for t in types
		],
		"approver": user_ref(default_shift_approver(employee)),
		"current_shift": current_shift(employee),
	}


@frappe.whitelist(methods=["POST"])
def request_create(shift_type: str, from_date: str, to_date: str | None = None) -> dict:
	"""Create an Open (Draft) Shift Request for the session employee, routed to their default shift
	approver; no `to_date` is open-ended.

	The insert runs with the caller's own permissions; HRMS validates the approver, the default
	shift and overlap with the employee's other requests (drafts included, when the timings
	overlap too; rejected requests excluded, see kinds.shift.free_rejected_dates)."""
	employee = get_session_employee()
	approver = default_shift_approver(employee)
	if not approver:
		frappe.throw(_("No shift request approver is set for you. Contact HR."))
	if not shift_type:
		frappe.throw(_("Shift type is required."))
	if not frappe.db.exists("Shift Type", shift_type):
		frappe.throw(_("Shift type {0} does not exist.").format(shift_type))
	if not from_date:
		frappe.throw(_("From date is required."))
	from_date = parse_date(from_date)
	to_date = parse_date(to_date) if to_date else None
	if to_date and to_date < from_date:
		frappe.throw(_("To date cannot be before from date"))

	values = {
		"doctype": "Shift Request",
		"employee": employee,
		"company": frappe.db.get_value("Employee", employee, "company"),
		"shift_type": shift_type,
		"from_date": from_date,
		"to_date": to_date,
		"status": "Draft",
		"approver": approver,
	}

	def insert(track):
		doc = track(frappe.get_doc(dict(values)))
		free_rejected_dates(doc)  # a rejected request does not block its dates
		doc.insert()
		return {"name": doc.name, "status": get_kind("shift").status(doc)}

	# A double tap (or an app retry) must create one draft: queue on this employee's lock, after
	# which HRMS's overlap check (plain reads, drafts included) sees the draft the other request
	# committed and refuses the second one.
	return run_locked(employee, insert)
