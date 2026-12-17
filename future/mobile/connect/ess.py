"""Home of Future ESS (design §14): the three figures, the latest announcements and the services flags.

The figures are view only, for the session employee:
- days_present_month: this calendar month's "present" of Future Connect's attendance calendar
  (connect.calendar.month_summary: attendance, approved regularisations, half days, with leave, holidays
  and the employment dates taking precedence as there), so both apps agree;
- leave_taken_year: approved, submitted Leave Application days in the current leave year (the active
  HRMS Leave Period covering today, else the calendar year, as connect.compoff); an application
  running across the year's start or end counts only its days inside it, by HRMS's own day count;
- leave_balance: the sum of today's balances of the employee's allocated leave types (v1
  leave.balances, HRMS's figures), unpaid leave types left out as on Future Connect's Home.

announcements are the first entries of Future Connect's published updates (connect.community.updates),
in the same shape; services is connect.home.services; server_time is the site's current time in
check-in's format ('YYYY-MM-DD HH:MM:SS')."""

import frappe
from frappe.utils import flt, get_first_day, getdate, now_datetime, nowdate
from hrms.hr.doctype.leave_application.leave_application import get_number_of_leave_days

from future.mobile.api.v1 import leave as v1_leave
from future.mobile.connect import calendar, community
from future.mobile.connect import home as connect_home
from future.mobile.connect.compoff import _leave_period
from future.mobile.connect.context import connect_api, current_employee
from future.mobile.utils.dates import fmt_datetime

ANNOUNCEMENTS = 3


@connect_api(methods=["GET"])
def home() -> dict:
	"""{days_present_month, leave_taken_year, leave_balance, announcements, services, server_time}."""
	employee = current_employee()
	today = getdate(nowdate())
	return {
		"days_present_month": _number(_days_present(employee.name, today)),
		"leave_taken_year": _number(_leave_taken(employee.name, employee.company)),
		"leave_balance": _number(_leave_balance()),
		"announcements": community.updates(0, ANNOUNCEMENTS)[:ANNOUNCEMENTS],
		"services": connect_home.services(frappe.session.user),
		"server_time": fmt_datetime(now_datetime()),
	}


def _days_present(employee: str, today) -> float:
	return flt(calendar.month_summary(employee, get_first_day(today))["present"])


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
