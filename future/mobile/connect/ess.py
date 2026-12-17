"""Home of Future ESS (design §14): the three figures, the latest announcements and the services flags.

The figures are view only, for the session employee:
- days_present_month: this calendar month's submitted Attendance, Present and Work From Home 1 each,
  Half Day 0.5;
- leave_taken_year: approved, submitted Leave Application days in the current leave year (the active
  HRMS Leave Period covering today, else the calendar year, as connect.compoff); an application
  running across the year's start or end counts only its days inside it, by HRMS's own day count;
- leave_balance: the sum of today's balances of the employee's allocated leave types (v1
  leave.balances, HRMS's figures), unpaid leave types left out as on Future Connect's Home.

announcements are the first entries of Future Connect's published updates (connect.community.updates),
in the same shape; services is connect.home.services."""

import frappe
from frappe.utils import flt, get_first_day, get_last_day, getdate, nowdate
from hrms.hr.doctype.leave_application.leave_application import get_number_of_leave_days

from future.mobile.api.v1 import leave as v1_leave
from future.mobile.connect import community
from future.mobile.connect import home as connect_home
from future.mobile.connect.compoff import _leave_period
from future.mobile.connect.context import connect_api, current_employee

ANNOUNCEMENTS = 3
PRESENT_WEIGHTS = {"Present": 1.0, "Work From Home": 1.0, "Half Day": 0.5}


@connect_api(methods=["GET"])
def home() -> dict:
	"""{days_present_month, leave_taken_year, leave_balance, announcements, services}."""
	employee = current_employee()
	today = getdate(nowdate())
	return {
		"days_present_month": _number(_days_present(employee.name, today)),
		"leave_taken_year": _number(_leave_taken(employee.name, employee.company)),
		"leave_balance": _number(_leave_balance()),
		"announcements": community.updates(0, ANNOUNCEMENTS)[:ANNOUNCEMENTS],
		"services": connect_home.services(frappe.session.user),
	}


def _days_present(employee: str, today) -> float:
	rows = frappe.get_all(
		"Attendance",
		filters={
			"employee": employee,
			"docstatus": 1,
			"status": ("in", list(PRESENT_WEIGHTS)),
			"attendance_date": ("between", [get_first_day(today), get_last_day(today)]),
		},
		pluck="status",
	)
	return sum(PRESENT_WEIGHTS[status] for status in rows)


def _leave_taken(employee: str, company: str) -> float:
	start, end = _leave_period(company)
	total = 0.0
	for r in frappe.get_all(
		"Leave Application",
		filters={
			"employee": employee,
			"docstatus": 1,
			"status": "Approved",
			"from_date": ("<=", end),
			"to_date": (">=", start),
		},
		fields=["leave_type", "from_date", "to_date", "half_day", "half_day_date", "total_leave_days"],
	):
		frm, to = getdate(r.from_date), getdate(r.to_date)
		if start <= frm and to <= end:
			total += flt(r.total_leave_days)
			continue
		frm, to = max(frm, start), min(to, end)
		half_day_date = r.half_day_date if r.half_day_date and frm <= getdate(r.half_day_date) <= to else None
		total += flt(
			get_number_of_leave_days(
				employee, r.leave_type, frm, to, r.half_day if half_day_date else None, half_day_date
			)
		)
	return total


def _leave_balance() -> float:
	lwps = set(frappe.get_all("Leave Type", filters={"is_lwp": 1}, pluck="name"))
	return sum(flt(b["balance"]) for b in v1_leave.balances() if b["leave_type"] not in lwps)


def _number(value: float) -> int | float:
	"""18 rather than 18.0; 1.5 stays."""
	value = flt(value, 2)
	return int(value) if value == int(value) else value
