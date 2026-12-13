"""Leave for the session employee: balances, types, holidays, preview, apply and withdraw."""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate
from hrms.api import get_holidays_for_employee
from hrms.hr.doctype.leave_application.leave_application import (
	get_leave_balance_on,
	get_leave_details,
	get_number_of_leave_days,
)

from future.mobile.kinds import get_kind
from future.mobile.connect.chain import first_approver
from future.mobile.utils.approvers import default_leave_approver
from future.mobile.utils.dates import parse_date
from future.mobile.utils.session import get_session_employee, run_locked


@frappe.whitelist(methods=["GET"])
def balances() -> list[dict]:
	"""Leave balance per allocated leave type, sorted by type."""
	employee = get_session_employee()
	allocation = get_leave_details(employee, nowdate())["leave_allocation"]
	return [
		{
			"leave_type": leave_type,
			"allocated": flt(d["total_leaves"]),
			"taken": flt(d["leaves_taken"]),
			"pending": flt(d["leaves_pending_approval"]),
			"balance": flt(d["remaining_leaves"]),
		}
		for leave_type, d in sorted(allocation.items())
	]


@frappe.whitelist(methods=["GET"])
def types() -> list[dict]:
	"""Leave types the employee can apply for: the allocated ones plus leave without pay."""
	employee = get_session_employee()
	details = get_leave_details(employee, nowdate())
	lwps = set(details["lwps"])
	return [
		{"leave_type": name, "is_lwp": name in lwps}
		for name in sorted(set(details["leave_allocation"]) | lwps)
	]


@frappe.whitelist(methods=["GET"])
def holidays(upcoming_only: int = 1) -> list[dict]:
	"""Holidays (weekly offs excluded) from the employee's holiday list."""
	employee = get_session_employee()
	today = getdate(nowdate())
	rows = [
		{"date": str(getdate(h["holiday_date"])), "description": h["description"] or ""}
		for h in get_holidays_for_employee(employee)
	]
	if cint(upcoming_only):
		rows = [r for r in rows if getdate(r["date"]) >= today]
	return sorted(rows, key=lambda r: r["date"])


@frappe.whitelist(methods=["GET"])
def preview(
	leave_type: str,
	from_date: str,
	to_date: str,
	half_day: int = 0,
	half_day_date: str | None = None,
) -> dict:
	"""Days, balance and approver for a leave application that has not been created yet.

	Like the Leave Application doctype, half_day=1 over several days without a half_day_date
	is not an error: HRMS then counts the full days."""
	employee = get_session_employee()
	from_date, to_date, half_day, half_day_date, is_lwp = _parse_request(
		leave_type, from_date, to_date, half_day, half_day_date
	)

	days = flt(get_number_of_leave_days(employee, leave_type, from_date, to_date, half_day, half_day_date))
	balance = balance_after = None
	if not is_lwp:
		balance = flt(
			get_leave_balance_on(
				employee, leave_type, from_date, to_date, consider_all_leaves_in_the_allocation_period=True
			)
		)
		balance_after = balance - days
	return {
		"days": days,
		"balance": balance,
		"balance_after": balance_after,
		"approver": _approver(employee),
	}


@frappe.whitelist(methods=["POST"])
def apply(
	leave_type: str,
	from_date: str,
	to_date: str,
	half_day: int = 0,
	half_day_date: str | None = None,
	reason: str = "",
) -> dict:
	"""Create an Open Leave Application for the session employee, routed to their leave approver.

	The insert runs with the caller's own permissions; HRMS validates balance, overlap and the rest.
	A double tap (or an app retry) must not create two drafts: see `run_locked`."""
	employee = get_session_employee()
	from_date, to_date, half_day, half_day_date, _is_lwp = _parse_request(
		leave_type, from_date, to_date, half_day, half_day_date
	)
	# HRMS's choice (Employee.leave_approver, else the department's first row), never the
	# employee's own user: their queue leaves it out, so it would wait forever (Plan 4 I2).
	# An employee with an approval chain goes to its level 1 (connect.chain.start sets it too).
	approver = first_approver(employee) or default_leave_approver(employee)
	if not approver and frappe.db.get_single_value(
		"HR Settings", "leave_approver_mandatory_in_leave_application"
	):
		frappe.throw(_("No leave approver is set for you. Contact HR."))

	values = {
		"doctype": "Leave Application",
		"employee": employee,
		"company": frappe.db.get_value("Employee", employee, "company"),
		"leave_type": leave_type,
		"from_date": from_date,
		"to_date": to_date,
		"half_day": half_day,
		"half_day_date": half_day_date,
		"description": reason or "",
		"leave_approver": approver,
		"posting_date": nowdate(),
		"status": "Open",
	}

	def insert(track):
		doc = track(frappe.get_doc(dict(values)))
		doc.insert()
		return {"name": doc.name, "status": doc.status, "total_leave_days": flt(doc.total_leave_days)}

	# A double tap (or an app retry) must create one draft: queue on this employee's lock, after
	# which HRMS's own overlap check (plain reads) sees a draft the other request committed.
	return run_locked(employee, insert)


@frappe.whitelist(methods=["POST"])
def withdraw(name: str) -> dict:
	"""Cancel the session employee's own Open draft application (see LeaveKind.withdraw); the same
	action as requests.withdraw(kind="leave"), kept with its original response for app builds
	already released."""
	result = get_kind("leave").withdraw(name, get_session_employee())
	return {"name": result["name"], "status": result["status"]}


def _parse_request(leave_type, from_date, to_date, half_day, half_day_date):
	"""Validate and normalise the fields shared by preview and apply.

	Returns (from_date, to_date, half_day, half_day_date, is_lwp)."""
	if not from_date or not to_date:
		frappe.throw(_("From date and to date are required."))
	from_date, to_date = parse_date(from_date), parse_date(to_date)
	if to_date < from_date:
		frappe.throw(_("To date cannot be before from date"))
	half_day = cint(half_day)
	if half_day and half_day_date:
		half_day_date = parse_date(half_day_date)
		if not from_date <= half_day_date <= to_date:
			frappe.throw(_("Half Day Date should be between From Date and To Date"))
	else:
		half_day_date = None

	is_lwp = frappe.db.get_value("Leave Type", leave_type, "is_lwp")
	if is_lwp is None:
		frappe.throw(_("Leave Type {0} does not exist.").format(leave_type))
	return from_date, to_date, half_day, half_day_date, cint(is_lwp)


def _approver(employee: str) -> dict | None:
	user = first_approver(employee) or default_leave_approver(employee)
	if not user:
		return None
	return {"user": user, "full_name": frappe.db.get_value("User", user, "full_name") or user}
