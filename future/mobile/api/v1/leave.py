"""Leave for the session employee: balances, types, holidays, preview, apply and withdraw."""

import frappe
from frappe import _
from frappe.utils import cint, flt, get_last_day, getdate, nowdate
from hrms.api import get_holidays_for_employee
from hrms.hr.doctype.leave_application.leave_application import (
	get_leave_balance_on,
	get_leave_details,
	get_number_of_leave_days,
)

from future.hr.consultant import policy
from future.mobile.kinds import get_kind
from future.mobile.connect import codes
from future.mobile.connect.chain import first_approver
from future.mobile.connect.context import get_settings
from future.mobile.connect.rules import split_by_month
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
	"""Leave types the employee can apply for: the allocated ones plus leave without pay. A
	consultant gets only Consultant Off (MCO) and leave without pay; staff never get MCO."""
	employee = get_session_employee()
	details = get_leave_details(employee, nowdate())
	lwps = set(details["lwps"])
	mco = policy.mco_leave_type()
	names = set(details["leave_allocation"]) | lwps
	if policy.is_consultant(employee):
		names = ({mco} if mco else set()) | lwps
	else:
		names.discard(mco)
	return [
		{
			"leave_type": name,
			"is_lwp": name in lwps,
			"code": codes.code_for(name, lwps),
			"label": codes.label_for(name),
		}
		for name in sorted(names)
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

	parts = _parts(leave_type, from_date, to_date, half_day, half_day_date)
	mco = policy.mco_leave_type()
	rows = []
	for p_from, p_to, p_half_day, p_half_date in parts:
		p_days = flt(get_number_of_leave_days(employee, leave_type, p_from, p_to, p_half_day, p_half_date))
		p_balance = None
		if mco and leave_type == mco:
			# MCO has no allocation: the balance is the one the fee run pays by (policy.mco_balance)
			p_balance = flt(policy.mco_balance(employee)["available"])
		elif not is_lwp:
			p_balance = flt(
				get_leave_balance_on(
					employee, leave_type, p_from, p_to, consider_all_leaves_in_the_allocation_period=True
				)
			)
		rows.append({"from_date": str(p_from), "to_date": str(p_to), "days": p_days, "balance": p_balance})
	days = sum(r["days"] for r in rows)
	# A split request is checked against each month's own allocation: the first part's balance is shown.
	balance = rows[0]["balance"]
	balance_after = None if balance is None else balance - rows[0]["days"]
	result = {
		"days": days,
		"balance": balance,
		"balance_after": balance_after,
		"approver": _approver(employee),
	}
	if len(rows) > 1:
		result["parts"] = rows
	if mco and leave_type == mco:
		result["mco_days"], result["mco_pending"] = _mco_month_days(
			employee, leave_type, from_date, to_date, half_day, half_day_date
		)
	return result


def _mco_month_days(employee, leave_type, from_date, to_date, half_day, half_day_date) -> tuple[float, float]:
	"""(days of this request, days of the employee's other open or approved MCO requests) that fall in
	the current month from today on: what can still use up this month's MCO available. Days before
	today are already counted as off in it; later months have their own days."""
	today = getdate(nowdate())
	month_end = getdate(get_last_day(today))

	def counted(start, end, half, half_date) -> float:
		start, end = max(getdate(start), today), min(getdate(end), month_end)
		if start > end:
			return 0.0
		half_date = getdate(half_date) if half_date else (start if cint(half) and start == end else None)
		if not (cint(half) and half_date and start <= half_date <= end):
			half_date = None
		return flt(
			get_number_of_leave_days(employee, leave_type, start, end, 1 if half_date else 0, half_date)
		)

	pending = frappe.get_all(
		"Leave Application",
		filters={
			"employee": employee,
			"leave_type": leave_type,
			"docstatus": ("<", 2),
			"status": ("in", ("Open", "Approved")),
			"from_date": ("<=", month_end),
			"to_date": (">=", today),
		},
		fields=["from_date", "to_date", "half_day", "half_day_date"],
	)
	return (
		counted(from_date, to_date, half_day, half_day_date),
		sum(counted(r.from_date, r.to_date, r.half_day, r.half_day_date) for r in pending),
	)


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

	parts = _parts(leave_type, from_date, to_date, half_day, half_day_date)
	split = len(parts) > 1
	group = frappe.generate_hash(length=10) if split else None
	company = frappe.db.get_value("Employee", employee, "company")

	def insert(track):
		# Every part or none: a failing part rolls back the earlier ones and its error is raised.
		frappe.db.savepoint("leave_split")
		results = []
		start = mark = len(frappe.local.message_log)
		try:
			for p_from, p_to, p_half_day, p_half_date in parts:
				mark = len(frappe.local.message_log)
				values = {
					"doctype": "Leave Application",
					"employee": employee,
					"company": company,
					"leave_type": leave_type,
					"from_date": p_from,
					"to_date": p_to,
					"half_day": p_half_day,
					"half_day_date": p_half_date,
					"description": reason or "",
					"leave_approver": approver,
					"posting_date": nowdate(),
					"status": "Open",
				}
				if split:
					values["custom_split_group"] = group
				doc = track(frappe.get_doc(values))
				doc.insert()
				results.append(
					{"name": doc.name, "status": doc.status, "total_leave_days": flt(doc.total_leave_days)}
				)
		except frappe.QueryDeadlockError:
			raise  # the savepoint is gone with the transaction; run_locked retries
		except Exception:
			try:
				frappe.db.rollback(save_point="leave_split")
			except Exception:
				pass
			# drop what the earlier parts queued; keep the failing part's own message and older ones
			del frappe.local.message_log[start:mark]
			raise
		return {**results[0], "names": [r["name"] for r in results], "split": split}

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


def _parts(leave_type, from_date, to_date, half_day, half_day_date) -> list[tuple]:
	"""[(from, to, half_day, half_day_date)]: CL and SL, allocated one month at a time, are cut at
	month ends (HRMS refuses an application across two allocations); every other type is one part."""
	settings = get_settings()
	if leave_type not in (settings.cl_leave_type, settings.sl_leave_type) or (
		from_date.year,
		from_date.month,
	) == (to_date.year, to_date.month):
		return [(from_date, to_date, half_day, half_day_date)]
	parts = split_by_month(from_date, to_date, half_day_date)
	if not half_day_date:
		# HRMS counts half_day=1 over several days without a date as full days, but a one-day part
		# with half_day=1 would count as a half day: pass 0 so the split totals match the unsplit.
		return [(a, b, 0, None) for a, b, _hd in parts]
	return [(a, b, 1 if hd else 0, hd) for a, b, hd in parts]


def _approver(employee: str) -> dict | None:
	user = first_approver(employee) or default_leave_approver(employee)
	if not user:
		return None
	return {"user": user, "full_name": frappe.db.get_value("User", user, "full_name") or user}
